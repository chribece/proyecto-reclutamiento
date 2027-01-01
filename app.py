from flask import (Flask, render_template, request, redirect, url_for, flash,
                   jsonify, abort, send_from_directory, session)
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from flask_mail import Mail, Message
from markupsafe import Markup
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash
from config import Config
from database import db
from report_generator import report_generator, create_pdf_response
from models import (Cargo, Candidato, Postulacion, EstadisticasRRHH, Usuario,
                    Referencia, Experiencia, EstadoPipeline, PasswordReset)
from forms import (CargoForm, CandidatoForm, CandidatoRegistroForm, PostulacionForm,
                   BusquedaCandidatoForm, LoginForm, RegisterForm, AdminUserForm,
                   ReferenciaForm, ExperienciaForm, RecuperarForm, RestablecerForm,
                   DISPONIBILIDAD_CHOICES)
from utils import formatear_fecha, formatear_fecha_ec, calcular_match
from datetime import datetime
from urllib.parse import urlparse
from uuid import uuid4
import hashlib
import json
import logging
import os
import re
import secrets
from functools import wraps

app = Flask(__name__)
app.config.from_object(Config)

# Detrás de nginx/traefik: toma IP y esquema reales de X-Forwarded-*.
if Config.TRUST_PROXY_HOPS > 0:
    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=Config.TRUST_PROXY_HOPS,
        x_proto=Config.TRUST_PROXY_HOPS,
        x_host=Config.TRUST_PROXY_HOPS,
    )

mail = Mail(app)
logger = logging.getLogger(__name__)


# ============ HELPERS DE CATÁLOGOS Y ARCHIVOS ============

def _sucursales_choices():
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id_sucursal, nombre FROM sucursales WHERE activa = TRUE ORDER BY nombre')
        return [(row['id_sucursal'], row['nombre']) for row in cursor.fetchall()]


def _cargos_choices():
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id_cargo, nombre, departamento FROM cargos WHERE estado = 'Activo' ORDER BY nombre")
        return [(row['id_cargo'], f"{row['nombre']} ({row['departamento']})") for row in cursor.fetchall()]


def _estados_choices():
    return [(estado.codigo, estado.descripcion) for estado in EstadoPipeline.get_all()]


def _registrar_documento(cursor, cedula, nombre_original, nombre_disco):
    """Inserta el CV de perfil en `documentos` (id_postulacion NULL)."""
    cursor.execute("SELECT id_tipo FROM cat_tipo_documento WHERE codigo = 'CV'")
    tipo = cursor.fetchone()
    if not tipo:
        raise ValueError('Catálogo cat_tipo_documento sin el tipo CV')
    cursor.execute(
        '''
        INSERT INTO documentos (cedula, id_postulacion, id_tipo,
                                nombre_archivo, ruta_archivo)
        VALUES (%s, NULL, %s, %s, %s)
        ''',
        (cedula, tipo['id_tipo'], nombre_original, nombre_disco),
    )


def _error_archivo_cv(curriculum_file):
    """Mensaje de error del CV (tipo o tamaño), o None si es válido."""
    if not curriculum_file or not curriculum_file.filename:
        return None
    if not curriculum_file.filename.lower().endswith('.pdf'):
        return 'El archivo debe ser un PDF'

    curriculum_file.seek(0, os.SEEK_END)
    file_size = curriculum_file.tell()
    curriculum_file.seek(0)
    if file_size > Config.MAX_CONTENT_LENGTH:
        return 'El archivo no puede superar los 5 MB'
    return None


def _nombre_visible_archivo(nombre):
    """Nombre para mostrar/descargar: conserva tildes y espacios, sin rutas.

    El archivo en disco siempre se llama uuid4().hex + '.pdf', así que este
    nombre es solo para la interfaz y para el `download_name`; aun así se quita
    cualquier componente de ruta y los caracteres de control.
    """
    base = os.path.basename((nombre or '').replace('\\', '/'))
    limpio = ''.join(c for c in base if c.isprintable()).strip()
    return limpio[:255] or 'curriculum.pdf'


def _guardar_curriculum(curriculum_file, cedula, cursor=None):
    """
    Guarda el PDF en Config.UPLOAD_FOLDER con nombre uuid4().hex + '.pdf' y
    registra la fila en `documentos` (id_postulacion NULL = CV de perfil).

    Con `cursor` usa la transacción abierta por el llamador (así el perfil y el
    CV se confirman juntos); sin él abre su propia conexión.
    Compensación: si la escritura en `documentos` falla, borra el archivo físico.
    Devuelve el nombre del archivo en disco, o None si no se subió nada.
    """
    if not curriculum_file or not curriculum_file.filename:
        return None
    error = _error_archivo_cv(curriculum_file)
    if error:
        raise ValueError(error)

    nombre_original = _nombre_visible_archivo(curriculum_file.filename)
    nombre_disco = f"{uuid4().hex}.pdf"
    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
    ruta_fisica = os.path.join(Config.UPLOAD_FOLDER, nombre_disco)

    curriculum_file.save(ruta_fisica)
    try:
        if cursor is not None:
            _registrar_documento(cursor, cedula, nombre_original, nombre_disco)
        else:
            with db.get_connection() as conn:
                _registrar_documento(conn.cursor(), cedula, nombre_original, nombre_disco)
    except Exception:
        try:
            os.remove(ruta_fisica)
        except OSError:
            pass
        raise
    return nombre_disco


def is_safe_url(target):
    """True solo para rutas relativas internas (evita open redirect)."""
    if not target:
        return False
    parsed = urlparse(target)
    return (not parsed.scheme and not parsed.netloc
            and target.startswith('/') and not target.startswith('//'))

# Configurar Flask-Login
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Por favor inicia sesión para acceder a esta página'
login_manager.login_message_category = 'warning'

@login_manager.user_loader
def load_user(user_id):
    return Usuario.get_by_id(int(user_id))

@app.context_processor
def inject_globals():
    from datetime import date
    return {
        'colors': Config.COLORS,
        'formatear_fecha': formatear_fecha,
        'formatear_fecha_ec': formatear_fecha_ec,
        'hoy': date.today()
    }

# ============ DECORADORES DE ROLES ============
def require_role(roles):
    """Decorador para verificar roles"""
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if not current_user.is_authenticated:
                flash('Por favor inicia sesión', 'warning')
                return redirect(url_for('login'))
            if current_user.rol_nombre not in roles:
                flash(f'No tienes permiso para acceder a esta página (rol: {current_user.rol_nombre})', 'error')
                return redirect(url_for('index'))
            return f(*args, **kwargs)
        return decorated_function
    return decorator

# ============ RUTAS DE AUTENTICACIÓN ============
@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    form = LoginForm()
    if form.validate_on_submit():
        try:
            
            # Buscar por email O nombre_usuario
            usuario = Usuario.get_by_email_or_username(form.email.data)
            
            if usuario:
                
                # Probar contraseña
                password_check = usuario.check_password(form.password.data)
                
                if password_check:
                    login_user(usuario, remember=True)

                    destino = _destino_seguro()

                    # Candidato sin perfil: primero lo completa y luego sigue
                    # al destino elegido (p. ej. la vacante de origen).
                    if usuario.rol_nombre == 'candidato' and not _tiene_perfil_candidato(usuario.email):
                        if destino:
                            return redirect(url_for('completar_perfil_candidato', next=destino))
                        return redirect(url_for('completar_perfil_candidato'))

                    if destino:
                        return redirect(destino)

                    flash(f'¡Bienvenido {usuario.nombre_usuario}!', 'success')
                    return redirect(url_for('index'))

        except Exception as e:
            logger.exception('Error inesperado en la vista')
            flash(f'Error en el sistema: {str(e)}', 'error')
            return render_template('login.html', form=form,
                                   next_url=_destino_seguro(),
                                   vacante_origen=_vacante_desde_next(_destino_seguro()))

        form.password.errors.append('Usuario/email o contraseña incorrectos')

    return render_template('login.html', form=form,
                           next_url=_destino_seguro(),
                           vacante_origen=_vacante_desde_next(_destino_seguro()))

@app.route('/registro', methods=['GET', 'POST'])
def registro():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    form = RegisterForm()
    siguiente = _destino_seguro()
    vacante_origen = _vacante_desde_next(siguiente)

    if form.validate_on_submit():
        try:
            # 🔒 SEGURIDAD: el registro público crea SIEMPRE Candidatos (rol 4).
            # RegisterForm ya no tiene campo "rol", así que cualquier valor
            # enviado por POST se descarta antes de llegar aquí.
            rol_id_forzado = 4  # 4 = Candidato

            # Generar nombre_usuario automáticamente desde el email
            nombre_usuario = form.email.data.split('@')[0]
            
            # Si el nombre_usuario ya existe, agregar un sufijo
            contador = 1
            nombre_usuario_original = nombre_usuario
            with db.get_connection() as conn:
                cursor = conn.cursor()
                while True:
                    cursor.execute('SELECT id_usuario FROM usuarios WHERE nombre_usuario = %s', (nombre_usuario,))
                    if not cursor.fetchone():
                        break
                    nombre_usuario = f"{nombre_usuario_original}{contador}"
                    contador += 1
            
            usuario = Usuario(
                nombre_usuario=nombre_usuario,
                email=form.email.data,
                rol_id=rol_id_forzado,  # Siempre forzado a Candidato
                activo=True
            )
            usuario.set_password(form.password.data)
            usuario.save()

            # Sesión nueva (evita fijación de sesión) e inicio automático.
            session.clear()
            login_user(usuario)

            flash('¡Cuenta creada! Completa tu perfil para postularte.', 'success')
            if siguiente:
                return redirect(url_for('completar_perfil_candidato', next=siguiente))
            return redirect(url_for('completar_perfil_candidato'))
        except Exception as e:
            flash(f'Error al crear la cuenta: {str(e)}', 'error')

    return render_template('registro.html', form=form, next_url=siguiente,
                           vacante_origen=vacante_origen)


def _hash_token(token):
    """Hash SHA-256 del token: en la base nunca se guarda el valor en claro."""
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def _enviar_enlace_recuperacion(usuario):
    """Crea el token y envía el correo. Silencioso si se pidió hace muy poco."""
    espera = Config.PASSWORD_RESET_ESPERA_MINUTOS * 60
    segundos = PasswordReset.segundos_desde_ultimo(usuario.id_usuario)

    if segundos is not None and segundos < espera:
        logger.info('Recuperación omitida por frecuencia: usuario %s', usuario.id_usuario)
        return

    ip = request.remote_addr
    if ip and PasswordReset.solicitudes_por_ip(
        ip, Config.PASSWORD_RESET_VENTANA_IP_MINUTOS
    ) >= Config.PASSWORD_RESET_MAX_POR_IP:
        logger.warning('Recuperación omitida por límite de IP: %s', ip)
        return

    token = secrets.token_urlsafe(32)
    PasswordReset.crear(
        usuario.id_usuario, _hash_token(token), ip,
        Config.PASSWORD_RESET_MINUTOS,
    )

    base = Config.APP_BASE_URL or request.url_root.rstrip('/')
    enlace = f'{base}{url_for("restablecer_password", token=token)}'
    minutos = Config.PASSWORD_RESET_MINUTOS

    mensaje = Message(
        'Restablece tu contraseña — Sistema de Reclutamiento GF',
        recipients=[usuario.email],
    )
    mensaje.body = (
        f'Hola {usuario.nombre_usuario},\n\n'
        'Recibimos una solicitud para restablecer la contraseña de tu cuenta en el\n'
        'Sistema de Reclutamiento GF.\n\n'
        f'Abre este enlace para crear una nueva contraseña (caduca en {minutos} minutos\n'
        'y solo puede usarse una vez):\n\n'
        f'{enlace}\n\n'
        'Si no solicitaste este cambio, ignora este mensaje: tu contraseña actual\n'
        'sigue funcionando.\n\n'
        'Guaranda Figueroa Repuestos Automotrices\n'
    )
    mensaje.html = render_template(
        'emails/recuperar_password.html',
        usuario=usuario, enlace=enlace, minutos=minutos,
    )

    try:
        mail.send(mensaje)
    except Exception:
        logger.exception('No se pudo enviar el correo de recuperación a %s', usuario.email)


@app.route('/recuperar', methods=['GET', 'POST'])
def recuperar_password():
    """Solicitud del enlace de recuperación (respuesta siempre idéntica)."""
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    form = RecuperarForm()
    enviado = False

    if form.validate_on_submit():
        enviado = True
        email = form.email.data.strip()
        usuario = Usuario.get_by_email(email) or Usuario.get_by_email(email.lower())
        if usuario:
            _enviar_enlace_recuperacion(usuario)

    return render_template('recuperar.html', form=form, enviado=enviado)


@app.route('/restablecer/<token>', methods=['GET', 'POST'])
def restablecer_password(token):
    """Nueva contraseña a partir del enlace enviado por correo."""
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    reset = PasswordReset.vigente(_hash_token(token))
    if not reset:
        flash('El enlace no es válido o ya expiró. Solicita uno nuevo.', 'warning')
        return redirect(url_for('recuperar_password'))

    form = RestablecerForm()

    if form.validate_on_submit():
        usuario = Usuario.get_by_id(reset.id_usuario)
        if not usuario:
            flash('La cuenta ya no está disponible.', 'error')
            return redirect(url_for('recuperar_password'))

        usuario.set_password(form.password.data)
        usuario.save()
        PasswordReset.marcar_usado(reset.id_reset)

        session.clear()
        login_user(usuario)

        flash('Contraseña actualizada. Bienvenido de nuevo.', 'success')
        return redirect(url_for('index'))

    return render_template('restablecer.html', form=form, token=token)


@app.route('/logout')
@login_required
def logout():
    logout_user()
    flash('Sesión cerrada correctamente', 'info')
    return redirect(url_for('login'))

@app.route('/')
def index():
    # Portada pública "Trabaja con Nosotros" para visitantes sin sesión.
    # No lleva @login_required: es la puerta de entrada al portal.
    if not current_user.is_authenticated:
        return render_template('landing.html')

    # Dashboard diferenciado por rol
    if current_user.rol_nombre == 'candidato':
        # Verificar si el candidato tiene perfil completo
        try:
            with db.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT cedula, nombre, apellido FROM candidatos WHERE email = %s LIMIT 1', (current_user.email,))
                candidato_row = cursor.fetchone()
            
            if not candidato_row:
                flash('Debes completar tu perfil de candidato para continuar', 'warning')
                return redirect(url_for('completar_perfil_candidato'))
            
            # Candidatos ven cargos disponibles
            cargos = Cargo.get_all(estado='Activo')
            
            # Extraer nombre y apellido del candidato
            candidato_nombre = candidato_row.get('nombre', '') if isinstance(candidato_row, dict) else candidato_row[1] if len(candidato_row) > 1 else ''
            candidato_apellido = candidato_row.get('apellido', '') if isinstance(candidato_row, dict) else candidato_row[2] if len(candidato_row) > 2 else ''
            candidato_nombre_completo = f"{candidato_nombre} {candidato_apellido}".strip()
            
            return render_template('candidato/dashboard.html', cargos=cargos, candidato_nombre=candidato_nombre_completo)
        except Exception as e:
            logger.exception('Error inesperado en la vista')
            flash(f'Error al cargar dashboard: {str(e)}', 'error')
            return render_template('candidato/dashboard.html', cargos=[], candidato_nombre=current_user.nombre_usuario)
    else:
        # Administrador, reclutador y gerente ven estadísticas
        try:
            stats = EstadisticasRRHH.get_dashboard_stats()
            return render_template('index.html', stats=stats)
        except Exception as e:
            logger.exception('Error inesperado en la vista')
            # Estadísticas por defecto si hay error
            stats = {
                'total_candidatos': 0,
                'candidatos_activos': 0,
                'total_postulaciones': 0,
                'postulaciones_pendientes': 0,
                'total_cargos': 0,
                'cargos_activos': 0
            }
            flash(f'Error al cargar estadísticas: {str(e)}', 'error')
            return render_template('index.html', stats=stats)

@app.route('/about')
def about():
    return render_template('about.html')

def _cargos_postulados(email):
    """ids de cargo a los que el candidato (por email) ya se postuló."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT p.id_cargo
              FROM postulaciones p
              JOIN candidatos c ON c.cedula = p.cedula
             WHERE c.email = %s AND p.activo = TRUE
        ''', (email,))
        return {row['id_cargo'] for row in cursor.fetchall()}


def _destino_seguro():
    """Devuelve el `next` recibido solo si es una ruta interna válida."""
    destino = request.values.get('next')
    return destino if is_safe_url(destino) else None


def _vacante_desde_next(destino):
    """Nombre de la vacante de origen si el `next` apunta a su detalle público."""
    if not destino:
        return None

    partes = destino.split('?', 1)[0].strip('/').split('/')
    if len(partes) != 2 or partes[0] != 'vacantes' or not partes[1].isdigit():
        return None

    try:
        cargo = _vacante_publica(int(partes[1]))
    except Exception:
        logger.exception('No se pudo resolver la vacante de origen del registro')
        return None

    if not cargo or cargo['estado'] != 'Activo':
        return None
    return cargo['nombre']


def _tiene_perfil_candidato(email):
    """True si el candidato ya registró su perfil (fila en candidatos)."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT 1 FROM candidatos WHERE email = %s LIMIT 1', (email,))
        return cursor.fetchone() is not None


def _vacante_publica(id_cargo):
    """Cargo activo con datos de sucursal (nombre y ciudad), o None."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT c.*, s.nombre AS nombre_sucursal, s.ciudad AS ciudad_sucursal
              FROM cargos c
              LEFT JOIN sucursales s ON c.id_sucursal = s.id_sucursal
             WHERE c.id_cargo = %s
        ''', (id_cargo,))
        return cursor.fetchone()


@app.route('/vacantes')
def vacantes_publicas():
    """Listado público de vacantes activas (solo lectura, sin login)."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT c.*, s.nombre AS nombre_sucursal, s.ciudad AS ciudad_sucursal
              FROM cargos c
              LEFT JOIN sucursales s ON c.id_sucursal = s.id_sucursal
             WHERE c.estado = 'Activo'
             ORDER BY c.fecha_cierre ASC NULLS LAST, c.fecha_creacion DESC
        ''')
        cargos = cursor.fetchall()

    postulados = set()
    if current_user.is_authenticated and current_user.rol_nombre == 'candidato':
        postulados = _cargos_postulados(current_user.email)

    return render_template('vacantes_publicas.html', cargos=cargos, postulados=postulados)


@app.route('/vacantes/<int:id_cargo>')
def vacante_detalle(id_cargo):
    """Detalle público de una vacante activa (solo lectura, sin login)."""
    cargo = _vacante_publica(id_cargo)

    if not cargo or cargo['estado'] != 'Activo':
        flash('La vacante no está disponible', 'warning')
        return redirect(url_for('vacantes_publicas'))

    ya_postulado = False
    if current_user.is_authenticated and current_user.rol_nombre == 'candidato':
        ya_postulado = id_cargo in _cargos_postulados(current_user.email)

    return render_template('vacante_detalle.html', cargo=cargo, ya_postulado=ya_postulado)

@app.route('/privacidad')
def privacidad():
    """Política de tratamiento de datos personales (LOPDP, Ecuador)."""
    return render_template('privacidad.html')

# ============ ASISTENTE DE PERFIL (4 PASOS) ============

MAX_EXPERIENCIAS = 3
MAX_ESTUDIOS = 3
MAX_REFERENCIAS = 3

# `estudios.nivel_estudio` es NOT NULL y el reporte de RRHH muestra el último
# nivel registrado, así que se ofrece una lista cerrada (no hay catálogo en BD).
NIVELES_ESTUDIO = (
    'Primaria',
    'Secundaria / Bachillerato',
    'Técnico',
    'Tecnológico',
    'Universitario (tercer nivel)',
    'Posgrado (cuarto nivel)',
)

# Mismo vocabulario que ya guarda `referencias_personales.relacion`.
RELACIONES_REFERENCIA = (
    'Familiar',
    'Amigo',
    'Compañero trabajo',
    'Jefe anterior',
    'Otro',
)

# Paso del asistente al que pertenece cada campo (para abrir el paso del error).
_CAMPOS_PASO = {
    'curriculum': 1,
    'cedula': 2, 'nombre': 2, 'apellido': 2, 'telefono': 2, 'direccion': 2,
    'resumen': 3, 'habilidades': 3, 'experiencia_anos': 3,
    'disponibilidad': 4, 'salario_esperado': 4,
}

# Claves con dato dentro de un bloque (para saber si está en uso).
_CAMPOS_BLOQUE = {
    'exp': ('empresa', 'cargo', 'fecha_inicio', 'fecha_fin', 'descripcion'),
    'estu': ('nivel_estudio', 'titulo_obtenido', 'institucion', 'fecha_inicio',
             'fecha_fin', 'id_estado'),
    'ref': ('nombre', 'telefono', 'relacion'),
}

# Teléfono: solo dígitos, celular de 10 o fijo de 9.
_PATRON_TELEFONO = r'(?:\d{9}|\d{10})'
_MENSAJE_TELEFONO = 'Ingresa un celular de 10 dígitos o un fijo de 9'


def _texto(valor):
    return (valor or '').strip()


def _fecha_iso(valor):
    """Fecha de la BD a texto ISO para <input type="date">."""
    return valor.isoformat() if hasattr(valor, 'isoformat') else _texto(valor)


def _fecha_valida(valor):
    """Texto ISO a date; None si viene vacío o mal formado."""
    if not valor:
        return None
    try:
        return datetime.strptime(valor, '%Y-%m-%d').date()
    except ValueError:
        return None


def _paso_de_campo(campo):
    if campo.startswith('exp_') or campo.startswith('estu_'):
        return 3
    if campo.startswith('ref_'):
        return 4
    return _CAMPOS_PASO.get(campo, 1)


def _cargo_destino(destino):
    """Cargo activo al que apunta `next` (/vacantes/<id> o /postular/<id>)."""
    if not destino:
        return None
    partes = destino.split('?', 1)[0].strip('/').split('/')
    if len(partes) != 2 or partes[0] not in ('vacantes', 'postular') or not partes[1].isdigit():
        return None
    cargo = _vacante_publica(int(partes[1]))
    if not cargo or cargo['estado'] != 'Activo':
        return None
    return cargo


def _perfil_candidato(email):
    """Fila de `candidatos` del usuario actual, o None si aún no tiene perfil."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM candidatos WHERE email = %s LIMIT 1', (email,))
        return cursor.fetchone()


def _telefono_candidato(cedula):
    """Teléfono principal (tabla `telefonos`), o cadena vacía."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT numero FROM telefonos WHERE cedula = %s ORDER BY id_telefono LIMIT 1',
                       (cedula,))
        fila = cursor.fetchone()
    return (fila['numero'] if fila else '') or ''


def _telefonos_por_cedula(cedulas):
    """{cedula: teléfono principal} para listados, con una sola consulta."""
    cedulas = [cedula for cedula in cedulas if cedula]
    if not cedulas:
        return {}
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT DISTINCT ON (cedula) cedula, numero
              FROM telefonos
             WHERE cedula = ANY(%s)
             ORDER BY cedula, id_telefono
        ''', (cedulas,))
        return {fila['cedula']: fila['numero'] for fila in cursor.fetchall()}


def _estudios_candidato(cedula):
    """Estudios del candidato con el estado del catálogo (los más recientes primero)."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT e.nivel_estudio, e.titulo_obtenido, e.institucion,
                   e.fecha_inicio, e.fecha_fin, s.descripcion AS estado
              FROM estudios e
              LEFT JOIN cat_estado_estudio s ON s.id_estado = e.id_estado
             WHERE e.cedula = %s
             ORDER BY e.fecha_inicio DESC NULLS LAST, e.id_estudio DESC
        ''', (cedula,))
        return cursor.fetchall()


def _cv_candidato(cedula):
    """Nombre del último CV registrado en `documentos`, o cadena vacía."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT d.nombre_archivo
              FROM documentos d
              JOIN cat_tipo_documento t ON t.id_tipo = d.id_tipo
             WHERE d.cedula = %s AND t.codigo = 'CV'
             ORDER BY d.fecha_subida DESC, d.id_documento DESC
             LIMIT 1
        ''', (cedula,))
        fila = cursor.fetchone()
    return (fila['nombre_archivo'] if fila else '') or ''


def _estados_estudio():
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT id_estado, codigo, descripcion '
                       'FROM cat_estado_estudio ORDER BY id_estado')
        return [dict(fila) for fila in cursor.fetchall()]


# ---------- Bloques dinámicos (experiencia, estudios, referencias) ----------

def _bloque_experiencia(fila=None):
    fila = fila or {}
    return {
        'id': fila.get('id_experiencia') or '',
        'empresa': fila.get('empresa') or '',
        'cargo': fila.get('cargo') or '',
        'fecha_inicio': _fecha_iso(fila.get('fecha_inicio')),
        'fecha_fin': _fecha_iso(fila.get('fecha_fin')),
        'actual': bool(fila.get('actual')),
        'descripcion': fila.get('descripcion') or '',
        'eliminar': False,
    }


def _bloque_estudio(fila=None):
    fila = fila or {}
    return {
        'id': fila.get('id_estudio') or '',
        'nivel_estudio': fila.get('nivel_estudio') or '',
        'titulo_obtenido': fila.get('titulo_obtenido') or '',
        'institucion': fila.get('institucion') or '',
        'fecha_inicio': _fecha_iso(fila.get('fecha_inicio')),
        'fecha_fin': _fecha_iso(fila.get('fecha_fin')),
        'id_estado': str(fila.get('id_estado') or ''),
        'eliminar': False,
    }


def _bloque_referencia(fila=None):
    fila = fila or {}
    return {
        'id': fila.get('id') or '',
        'nombre': fila.get('nombre') or '',
        'telefono': fila.get('telefono') or '',
        'relacion': fila.get('relacion') or '',
        'eliminar': False,
    }


def _bloques_vacios():
    return {
        'exp': [_bloque_experiencia() for _ in range(MAX_EXPERIENCIAS)],
        'estu': [_bloque_estudio() for _ in range(MAX_ESTUDIOS)],
        'ref': [_bloque_referencia() for _ in range(MAX_REFERENCIAS)],
    }


def _con_visibilidad(bloques):
    """Marca qué bloques se muestran (tiene datos o ya existe en la BD)."""
    for clave, campos in _CAMPOS_BLOQUE.items():
        for bloque in bloques[clave]:
            bloque['visible'] = not bloque['eliminar'] and bool(
                bloque['id'] or bloque.get('actual')
                or any(_texto(bloque.get(campo)) for campo in campos))
    return bloques


def _bloques_desde_bd(perfil):
    bloques = _bloques_vacios()
    if not perfil:
        return bloques

    cedula = perfil['cedula']
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT id_experiencia, empresa, cargo, fecha_inicio, fecha_fin, actual, descripcion
              FROM experiencias
             WHERE cedula = %s
             ORDER BY fecha_inicio DESC, id_experiencia
        ''', (cedula,))
        for i, fila in enumerate(cursor.fetchall()[:MAX_EXPERIENCIAS]):
            bloques['exp'][i] = _bloque_experiencia(fila)

        cursor.execute('''
            SELECT id_estudio, nivel_estudio, titulo_obtenido, institucion,
                   fecha_inicio, fecha_fin, id_estado
              FROM estudios
             WHERE cedula = %s
             ORDER BY id_estudio
        ''', (cedula,))
        for i, fila in enumerate(cursor.fetchall()[:MAX_ESTUDIOS]):
            bloques['estu'][i] = _bloque_estudio(fila)

        cursor.execute('''
            SELECT id, nombre, telefono, relacion
              FROM referencias_personales
             WHERE cedula = %s
             ORDER BY id
        ''', (cedula,))
        for i, fila in enumerate(cursor.fetchall()[:MAX_REFERENCIAS]):
            bloques['ref'][i] = _bloque_referencia(fila)

    return _con_visibilidad(bloques)


def _bloques_desde_formulario(form_data):
    """Reconstruye los bloques con lo enviado (no se pierde nada al fallar)."""
    bloques = {'exp': [], 'estu': [], 'ref': []}
    for i in range(MAX_EXPERIENCIAS):
        bloques['exp'].append({
            'id': _texto(form_data.get(f'exp_{i}-id')),
            'empresa': _texto(form_data.get(f'exp_{i}-empresa')),
            'cargo': _texto(form_data.get(f'exp_{i}-cargo')),
            'fecha_inicio': _texto(form_data.get(f'exp_{i}-fecha_inicio')),
            'fecha_fin': _texto(form_data.get(f'exp_{i}-fecha_fin')),
            'actual': form_data.get(f'exp_{i}-actual') == 'y',
            'descripcion': _texto(form_data.get(f'exp_{i}-descripcion')),
            'eliminar': form_data.get(f'exp_{i}-eliminar') == '1',
        })
    for i in range(MAX_ESTUDIOS):
        bloques['estu'].append({
            'id': _texto(form_data.get(f'estu_{i}-id')),
            'nivel_estudio': _texto(form_data.get(f'estu_{i}-nivel_estudio')),
            'titulo_obtenido': _texto(form_data.get(f'estu_{i}-titulo_obtenido')),
            'institucion': _texto(form_data.get(f'estu_{i}-institucion')),
            'fecha_inicio': _texto(form_data.get(f'estu_{i}-fecha_inicio')),
            'fecha_fin': _texto(form_data.get(f'estu_{i}-fecha_fin')),
            'id_estado': _texto(form_data.get(f'estu_{i}-id_estado')),
            'eliminar': form_data.get(f'estu_{i}-eliminar') == '1',
        })
    for i in range(MAX_REFERENCIAS):
        bloques['ref'].append({
            'id': _texto(form_data.get(f'ref_{i}-id')),
            'nombre': _texto(form_data.get(f'ref_{i}-nombre')),
            'telefono': _texto(form_data.get(f'ref_{i}-telefono')),
            'relacion': _texto(form_data.get(f'ref_{i}-relacion')),
            'eliminar': form_data.get(f'ref_{i}-eliminar') == '1',
        })
    return _con_visibilidad(bloques)


# ---------- Validación ----------

def _mensaje_wtforms(mensaje):
    """Traduce los mensajes por defecto de WTForms (vienen en inglés)."""
    traducciones = {
        'This field is required.': 'Este campo es obligatorio',
        'Not a valid float value.': 'Ingresa un monto válido (solo números)',
        'Not a valid integer value.': 'Ingresa un número entero',
        'Not a valid choice.': 'Selecciona una opción válida',
    }
    if mensaje in traducciones:
        return traducciones[mensaje]
    if mensaje.startswith('Number must be at least'):
        return 'El valor no puede ser negativo'
    if mensaje.startswith('Number must be between'):
        return 'El valor está fuera del rango permitido'
    if mensaje.startswith('Field must be between'):
        return 'La longitud del texto no es válida'
    if mensaje.startswith('Field must be at least'):
        return 'El texto es demasiado corto'
    if mensaje.startswith('Field must be at most'):
        return 'El texto es demasiado largo'
    return mensaje


def _errores_wtforms(form):
    errores = {}
    for campo, mensajes in form.errors.items():
        if campo == 'csrf_token':
            errores['_general'] = 'Tu sesión expiró. Revisa los datos y vuelve a enviar.'
            continue
        errores[campo] = _mensaje_wtforms(mensajes[0])
    return errores


def _validar_experiencias(form_data, errores):
    for i in range(MAX_EXPERIENCIAS):
        if form_data.get(f'exp_{i}-eliminar') == '1':
            continue
        empresa = _texto(form_data.get(f'exp_{i}-empresa'))
        cargo = _texto(form_data.get(f'exp_{i}-cargo'))
        inicio = _texto(form_data.get(f'exp_{i}-fecha_inicio'))
        fin = _texto(form_data.get(f'exp_{i}-fecha_fin'))
        if not any((empresa, cargo, inicio, fin)):
            continue

        if not empresa:
            errores[f'exp_{i}-empresa'] = 'Indica la empresa'
        if not cargo:
            errores[f'exp_{i}-cargo'] = 'Indica el cargo'

        inicio_dt = _fecha_valida(inicio)
        fin_dt = _fecha_valida(fin)
        if not inicio:
            errores[f'exp_{i}-fecha_inicio'] = 'Indica la fecha de inicio'
        elif not inicio_dt:
            errores[f'exp_{i}-fecha_inicio'] = 'Fecha no válida'
        if fin and not fin_dt:
            errores[f'exp_{i}-fecha_fin'] = 'Fecha no válida'
        elif inicio_dt and fin_dt and fin_dt < inicio_dt:
            errores[f'exp_{i}-fecha_fin'] = 'El inicio no puede ser posterior al fin'


def _validar_estudios(form_data, errores, estados_validos):
    for i in range(MAX_ESTUDIOS):
        if form_data.get(f'estu_{i}-eliminar') == '1':
            continue
        nivel = _texto(form_data.get(f'estu_{i}-nivel_estudio'))
        titulo = _texto(form_data.get(f'estu_{i}-titulo_obtenido'))
        institucion = _texto(form_data.get(f'estu_{i}-institucion'))
        inicio = _texto(form_data.get(f'estu_{i}-fecha_inicio'))
        fin = _texto(form_data.get(f'estu_{i}-fecha_fin'))
        estado = _texto(form_data.get(f'estu_{i}-id_estado'))
        if not any((nivel, titulo, institucion, inicio, fin)):
            continue

        if not nivel:
            errores[f'estu_{i}-nivel_estudio'] = 'Selecciona el nivel de estudio'
        elif nivel not in NIVELES_ESTUDIO:
            errores[f'estu_{i}-nivel_estudio'] = 'Selecciona un nivel de estudio válido'

        if estado and estado not in estados_validos:
            errores[f'estu_{i}-id_estado'] = 'Selecciona un estado válido'

        inicio_dt = _fecha_valida(inicio)
        fin_dt = _fecha_valida(fin)
        if inicio and not inicio_dt:
            errores[f'estu_{i}-fecha_inicio'] = 'Fecha no válida'
        if fin and not fin_dt:
            errores[f'estu_{i}-fecha_fin'] = 'Fecha no válida'
        elif inicio_dt and fin_dt and fin_dt < inicio_dt:
            errores[f'estu_{i}-fecha_fin'] = 'El inicio no puede ser posterior al fin'


def _validar_referencias(form_data, errores):
    for i in range(MAX_REFERENCIAS):
        if form_data.get(f'ref_{i}-eliminar') == '1':
            continue
        nombre = _texto(form_data.get(f'ref_{i}-nombre'))
        telefono = _texto(form_data.get(f'ref_{i}-telefono'))
        relacion = _texto(form_data.get(f'ref_{i}-relacion'))
        if not any((nombre, telefono, relacion)):
            continue

        if not nombre:
            errores[f'ref_{i}-nombre'] = 'Indica el nombre completo'
        if not telefono:
            errores[f'ref_{i}-telefono'] = 'Indica el teléfono'
        elif not re.fullmatch(_PATRON_TELEFONO, telefono):
            errores[f'ref_{i}-telefono'] = _MENSAJE_TELEFONO
        if not relacion:
            errores[f'ref_{i}-relacion'] = 'Selecciona el tipo de referencia'
        elif relacion not in RELACIONES_REFERENCIA:
            errores[f'ref_{i}-relacion'] = 'Selecciona un tipo de referencia válido'


def _validar_asistente(form, perfil):
    """Errores de todo el asistente: {campo: mensaje}."""
    form_data = request.form
    errores = _errores_wtforms(form)

    # La cédula identifica al candidato: no puede pertenecer a otra cuenta.
    cedula = _texto(form.cedula.data)
    if cedula and not perfil and 'cedula' not in errores:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT email FROM candidatos WHERE cedula = %s LIMIT 1', (cedula,))
            fila = cursor.fetchone()
        if fila and (fila['email'] or '').lower() != (current_user.email or '').lower():
            errores['cedula'] = 'Esta cédula ya está registrada con otra cuenta'

    telefono = _texto(form_data.get('telefono'))
    if not telefono:
        errores['telefono'] = 'El teléfono es obligatorio'
    elif not re.fullmatch(_PATRON_TELEFONO, telefono):
        errores['telefono'] = _MENSAJE_TELEFONO

    if not _texto(form.disponibilidad.data):
        errores['disponibilidad'] = 'Selecciona tu disponibilidad'

    archivo = request.files.get('curriculum')
    error_cv = _error_archivo_cv(archivo)
    if error_cv:
        errores['curriculum'] = error_cv
    elif not perfil and not archivo:
        errores['curriculum'] = 'Adjunta tu hoja de vida en PDF'

    _validar_experiencias(form_data, errores)
    _validar_estudios(form_data, errores,
                      {str(estado['id_estado']) for estado in _estados_estudio()})
    _validar_referencias(form_data, errores)
    return errores


# ---------- Persistencia ----------

def _guardar_telefono(cursor, cedula, numero):
    """Actualiza el teléfono principal o lo crea. No borra teléfonos extra."""
    if not numero:
        return
    cursor.execute('SELECT id_telefono FROM telefonos WHERE cedula = %s ORDER BY id_telefono LIMIT 1',
                   (cedula,))
    fila = cursor.fetchone()
    if fila:
        cursor.execute('UPDATE telefonos SET numero = %s WHERE id_telefono = %s',
                       (numero, fila['id_telefono']))
    else:
        cursor.execute("INSERT INTO telefonos (cedula, numero, tipo) VALUES (%s, %s, 'Celular')",
                       (cedula, numero))


def _id_bloque(bloque, existentes):
    """Id entero del bloque si existe en la BD, si no None."""
    valor = str(bloque.get('id') or '')
    return int(valor) if valor.isdigit() and int(valor) in existentes else None


def _sincronizar_experiencias(cursor, cedula, bloques):
    """Actualiza, inserta y borra solo lo que el candidato quitó explícitamente."""
    cursor.execute('SELECT id_experiencia FROM experiencias WHERE cedula = %s', (cedula,))
    existentes = {fila['id_experiencia'] for fila in cursor.fetchall()}

    for bloque in bloques:
        id_bloque = _id_bloque(bloque, existentes)
        if bloque['eliminar']:
            if id_bloque:
                cursor.execute('DELETE FROM experiencias WHERE id_experiencia = %s AND cedula = %s',
                               (id_bloque, cedula))
            continue
        if not bloque['empresa'] and not bloque['cargo']:
            continue

        valores = (
            bloque['empresa'],
            bloque['cargo'],
            _fecha_valida(bloque['fecha_inicio']),
            None if bloque['actual'] else _fecha_valida(bloque['fecha_fin']),
            bloque['actual'],
            bloque['descripcion'],
        )
        if id_bloque:
            cursor.execute('''
                UPDATE experiencias
                   SET empresa = %s, cargo = %s, fecha_inicio = %s, fecha_fin = %s,
                       actual = %s, descripcion = %s
                 WHERE id_experiencia = %s AND cedula = %s
            ''', valores + (id_bloque, cedula))
        else:
            cursor.execute('''
                INSERT INTO experiencias (empresa, cargo, fecha_inicio, fecha_fin,
                                          actual, descripcion, cedula)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            ''', valores + (cedula,))


def _sincronizar_estudios(cursor, cedula, bloques):
    cursor.execute('SELECT id_estudio FROM estudios WHERE cedula = %s', (cedula,))
    existentes = {fila['id_estudio'] for fila in cursor.fetchall()}

    for bloque in bloques:
        id_bloque = _id_bloque(bloque, existentes)
        if bloque['eliminar']:
            if id_bloque:
                cursor.execute('DELETE FROM estudios WHERE id_estudio = %s AND cedula = %s',
                               (id_bloque, cedula))
            continue
        if not bloque['nivel_estudio']:
            continue

        estado = bloque['id_estado'] if str(bloque['id_estado']).isdigit() else None
        valores = (
            bloque['nivel_estudio'],
            bloque['titulo_obtenido'] or None,
            bloque['institucion'] or None,
            _fecha_valida(bloque['fecha_inicio']),
            _fecha_valida(bloque['fecha_fin']),
            int(estado) if estado else None,
        )
        if id_bloque:
            cursor.execute('''
                UPDATE estudios
                   SET nivel_estudio = %s, titulo_obtenido = %s, institucion = %s,
                       fecha_inicio = %s, fecha_fin = %s, id_estado = %s
                 WHERE id_estudio = %s AND cedula = %s
            ''', valores + (id_bloque, cedula))
        else:
            cursor.execute('''
                INSERT INTO estudios (nivel_estudio, titulo_obtenido, institucion,
                                      fecha_inicio, fecha_fin, id_estado, cedula)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            ''', valores + (cedula,))


def _sincronizar_referencias(cursor, cedula, bloques):
    cursor.execute('SELECT id FROM referencias_personales WHERE cedula = %s', (cedula,))
    existentes = {fila['id'] for fila in cursor.fetchall()}

    for bloque in bloques:
        id_bloque = _id_bloque(bloque, existentes)
        if bloque['eliminar']:
            if id_bloque:
                cursor.execute(
                    'DELETE FROM referencias_personales WHERE id = %s AND cedula = %s',
                    (id_bloque, cedula))
            continue
        if not bloque['nombre']:
            continue

        # `descripcion` (contestación) es de uso interno: si la fila ya existía
        # se conserva tal cual y en las nuevas queda en su valor por defecto.
        if id_bloque:
            cursor.execute('''
                UPDATE referencias_personales
                   SET nombre = %s, telefono = %s, relacion = %s
                 WHERE id = %s AND cedula = %s
            ''', (bloque['nombre'], bloque['telefono'], bloque['relacion'],
                  id_bloque, cedula))
        else:
            cursor.execute('''
                INSERT INTO referencias_personales (nombre, telefono, relacion, cedula)
                VALUES (%s, %s, %s, %s)
            ''', (bloque['nombre'], bloque['telefono'], bloque['relacion'], cedula))


def _registrar_postulacion(cursor, cedula, id_cargo):
    """Crea la postulación si no existe. True solo si se creó ahora."""
    cursor.execute('SELECT 1 FROM postulaciones WHERE cedula = %s AND id_cargo = %s LIMIT 1',
                   (cedula, id_cargo))
    if cursor.fetchone():
        return False
    cursor.execute('''
        INSERT INTO postulaciones (cedula, id_cargo, estado, fuente_reclutamiento)
        VALUES (%s, %s, 'recibido', 'Web corporativa')
        ON CONFLICT DO NOTHING
    ''', (cedula, id_cargo))
    return cursor.rowcount > 0


def _guardar_asistente(perfil, cargo, form, bloques, archivo_cv, sin_experiencia=False):
    """Guarda perfil, teléfono, experiencia, estudios, referencias, CV y postulación.

    Todo va en una sola transacción. Devuelve True si la postulación al cargo de
    destino quedó creada en esta llamada.
    """
    cedula = perfil['cedula'] if perfil else _texto(form.cedula.data)
    habilidades = [h.strip() for h in _texto(form.habilidades.data).split(',') if h.strip()]
    salario = form.salario_esperado.data
    # "No tengo experiencia" manda: los años se guardan en 0 aunque el campo
    # conserve un valor previo (queda oculto en el paso 3).
    experiencia_anos = 0 if sin_experiencia else (form.experiencia_anos.data or 0)

    datos = (
        _texto(form.nombre.data),
        _texto(form.apellido.data),
        current_user.email,
        _texto(form.resumen.data),
        json.dumps(habilidades, ensure_ascii=False) if habilidades else '[]',
        experiencia_anos,
        _texto(form.direccion.data),
        form.disponibilidad.data,
        float(salario) if salario is not None else None,
    )

    nombre_cv = None
    try:
        with db.get_connection() as conn:
            cursor = conn.cursor()

            if perfil:
                cursor.execute('''
                    UPDATE candidatos
                       SET nombre = %s, apellido = %s, email = %s, resumen = %s,
                           habilidades = %s, experiencia_anos = %s, direccion = %s,
                           disponibilidad = %s, salario_esperado = %s
                     WHERE cedula = %s
                ''', datos + (cedula,))
            else:
                cursor.execute('''
                    INSERT INTO candidatos (nombre, apellido, email, resumen, habilidades,
                                            experiencia_anos, direccion, disponibilidad,
                                            salario_esperado, cedula)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ''', datos + (cedula,))

            _guardar_telefono(cursor, cedula, _texto(request.form.get('telefono')))
            if not sin_experiencia:
                _sincronizar_experiencias(cursor, cedula, bloques['exp'])
            _sincronizar_estudios(cursor, cedula, bloques['estu'])
            _sincronizar_referencias(cursor, cedula, bloques['ref'])
            nombre_cv = _guardar_curriculum(archivo_cv, cedula, cursor)

            if cargo:
                return _registrar_postulacion(cursor, cedula, cargo['id_cargo'])
            return False
    except Exception:
        # Si la transacción se cae después de escribir el PDF, se borra el
        # archivo para no dejar huérfanos en UPLOAD_FOLDER.
        if nombre_cv:
            try:
                os.remove(os.path.join(Config.UPLOAD_FOLDER, nombre_cv))
            except OSError:
                pass
        raise


# ---------- Render ----------

def _precargar_asistente(form, perfil):
    if not perfil:
        form.disponibilidad.data = ''
        return
    candidato = Candidato.from_row(perfil)
    form.cedula.data = candidato.cedula
    form.nombre.data = candidato.nombre
    form.apellido.data = candidato.apellido
    form.direccion.data = candidato.direccion
    form.resumen.data = candidato.resumen
    form.habilidades.data = ', '.join(candidato.habilidades)
    form.experiencia_anos.data = candidato.experiencia_anos
    form.disponibilidad.data = candidato.disponibilidad or ''
    form.salario_esperado.data = candidato.salario_esperado or None


def _render_asistente(perfil, cargo, destino, *, form=None, bloques=None, errores=None,
                      paso=1, sin_experiencia=False, telefono='', precargar=False,
                      restaurar_borrador=False, status=200):
    """Renderiza el asistente (también desde el manejador de 413)."""
    form = form or CandidatoRegistroForm()
    form.disponibilidad.choices = [('', 'Selecciona una opción'), *DISPONIBILIDAD_CHOICES]
    if precargar or not form.is_submitted():
        _precargar_asistente(form, perfil)

    html = render_template(
        'candidato/completar_perfil.html',
        form=form,
        cargo=cargo,
        perfil=perfil,
        bloques=bloques or _bloques_desde_bd(perfil),
        errores=errores or {},
        paso=paso,
        sin_experiencia=sin_experiencia,
        telefono=telefono,
        cv_nombre=_cv_candidato(perfil['cedula']) if perfil else '',
        estados_estudio=_estados_estudio(),
        niveles_estudio=NIVELES_ESTUDIO,
        relaciones=RELACIONES_REFERENCIA,
        next_url=destino,
        accion_final='Enviar postulación' if cargo else 'Guardar perfil',
        max_experiencias=MAX_EXPERIENCIAS,
        max_estudios=MAX_ESTUDIOS,
        max_referencias=MAX_REFERENCIAS,
        restaurar_borrador=restaurar_borrador,
    )
    return html, status


@app.errorhandler(413)
def _archivo_demasiado_grande(_error):
    """MAX_CONTENT_LENGTH corta la petición antes de la vista: se avisa en el paso 1.

    No se puede leer `request.form`/`request.values` aquí: el cuerpo se descartó
    al superar el límite y volvería a lanzar 413. El `next` se toma de la query.
    """
    if request.endpoint != 'completar_perfil_candidato' or not current_user.is_authenticated:
        return 'El archivo supera el tamaño permitido (5 MB)', 413

    destino = request.args.get('next')
    destino = destino if is_safe_url(destino) else None

    return _render_asistente(
        _perfil_candidato(current_user.email),
        _cargo_destino(destino),
        destino,
        # formdata=None evita que el formulario vuelva a leer el cuerpo (413).
        form=CandidatoRegistroForm(formdata=None),
        errores={'curriculum': 'El archivo no puede superar los 5 MB'},
        paso=1,
        precargar=True,
        restaurar_borrador=True,
        status=413,
    )


@app.route('/completar-perfil', methods=['GET', 'POST'])
@login_required
@require_role(['candidato'])
def completar_perfil_candidato():
    """Asistente de 4 pasos: CV, datos básicos, experiencia/estudios y envío."""
    destino = _destino_seguro()
    cargo = _cargo_destino(destino)
    perfil = _perfil_candidato(current_user.email)

    if request.method == 'GET':
        return _render_asistente(perfil, cargo, destino,
                                 telefono=_telefono_candidato(perfil['cedula']) if perfil else '')

    form = CandidatoRegistroForm()
    form.disponibilidad.choices = [('', 'Selecciona una opción'), *DISPONIBILIDAD_CHOICES]
    form.validate()

    bloques = _bloques_desde_formulario(request.form)
    errores = _validar_asistente(form, perfil)
    paso = min((_paso_de_campo(campo) for campo in errores), default=1)
    sin_experiencia = request.form.get('sin_experiencia') == 'y'

    if not errores:
        try:
            creada = _guardar_asistente(perfil, cargo, form, bloques,
                                        request.files.get('curriculum'),
                                        sin_experiencia)
        except ValueError as exc:
            errores['curriculum'] = str(exc)
            paso = 1
        except Exception:
            logger.exception('Error guardando el perfil del candidato')
            errores['_general'] = 'No pudimos guardar tu perfil. Intenta de nuevo en unos minutos.'
            paso = 1
        else:
            enlace = url_for('mis_postulaciones')
            if cargo and creada:
                flash(Markup('¡Postulación enviada a <strong>{}</strong>!')
                      .format(cargo['nombre']), 'success')
            elif cargo:
                flash(Markup('Tu perfil quedó actualizado; ya tenías una postulación a '
                             '<strong>{}</strong>.').format(cargo['nombre']), 'success')
            else:
                flash('¡Perfil guardado! Ya puedes postularte a las vacantes.', 'success')
            return redirect(enlace if cargo else url_for('cargos_candidato'))

    return _render_asistente(
        perfil, cargo, destino,
        form=form,
        bloques=bloques,
        errores=errores,
        paso=paso,
        sin_experiencia=request.form.get('sin_experiencia') == 'y',
        telefono=_texto(request.form.get('telefono')),
        status=422,
    )


# ============ RUTAS CANDIDATOS - Ver cargos y postulase ============
@app.route('/cargos-disponibles')
@login_required
@require_role(['candidato'])
def cargos_candidato():
    """Muestra cargos disponibles para que los candidatos se postlen"""
    # Verificar si el candidato tiene perfil completo
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT cedula FROM candidatos WHERE email = %s LIMIT 1', (current_user.email,))
        result = cursor.fetchone()
    
    if not result:
        flash('Debes completar tu perfil de candidato para ver las vacantes disponibles', 'warning')
        return redirect(url_for('completar_perfil_candidato'))
    
    cargos = Cargo.get_all(estado='Activo')
    return render_template('candidato/cargos_disponibles.html', cargos=cargos)

@app.route('/mis-postulaciones')
@login_required
@require_role(['candidato'])
def mis_postulaciones():
    """Muestra postulaciones del candidato actual"""
    # Obtenemos la cedula del candidato desde el email del usuario
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT cedula FROM candidatos WHERE email = %s LIMIT 1
        ''', (current_user.email,))
        result = cursor.fetchone()
    
    if not result:
        flash('Debes completar tu perfil de candidato para ver tus postulaciones', 'warning')
        return redirect(url_for('completar_perfil_candidato'))
    
    cedula_candidato = result['cedula']
    
    # Obtenemos todas las postulaciones del candidato
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT p.*, c.nombre as cargo_nombre, c.departamento, ce.nombre, ce.apellido
            FROM postulaciones p
            JOIN cargos c ON p.id_cargo = c.id_cargo
            JOIN candidatos ce ON p.cedula = ce.cedula
            WHERE p.cedula = %s
            ORDER BY p.fecha_postulacion DESC
        ''', (cedula_candidato,))
        postulaciones = cursor.fetchall()
    
    return render_template('candidato/mis_postulaciones.html', postulaciones=postulaciones)

@app.route('/postular/<int:id_cargo>', methods=['GET', 'POST'])
@login_required
@require_role(['candidato'])
def postular_a_cargo(id_cargo):
    """Formulario para que el candidato se postule a una vacante"""
    cargo = Cargo.get_by_id(id_cargo)
    if not cargo or cargo.estado != 'Activo':
        flash('La vacante no está disponible', 'error')
        return redirect(url_for('cargos_candidato'))
    
    # Obtener datos del candidato
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM candidatos WHERE email = %s LIMIT 1
        ''', (current_user.email,))
        candidato = cursor.fetchone()
    
    if not candidato:
        flash('Debes completar tu perfil de candidato para postularte a vacantes', 'warning')
        return redirect(url_for('completar_perfil_candidato',
                                next=url_for('postular_a_cargo', id_cargo=id_cargo)))
    
    if request.method == 'POST':
        # Verificar si ya está postulado
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id_postulacion FROM postulaciones 
                WHERE cedula = %s AND id_cargo = %s
            ''', (candidato['cedula'], id_cargo))
            existe = cursor.fetchone()
        
        if existe:
            flash('Ya te has postulado a esta vacante previamente', 'warning')
            return redirect(url_for('cargos_candidato'))
        
        # Insertar postulación
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                INSERT INTO postulaciones (cedula, id_cargo, estado, fuente_reclutamiento, fecha_postulacion)
                VALUES (%s, %s, %s, %s, NOW())
            ''', (candidato['cedula'], id_cargo, 'recibido', 'Web corporativa'))
            conn.commit()
        
        flash(f'¡Postulación enviada exitosamente a {cargo.nombre}!', 'success')
        return redirect(url_for('mis_postulaciones'))
    
    return render_template('candidato/postular.html', cargo=cargo, candidato=candidato)

# ============ RUTAS CARGOS ============
@app.route('/cargos')
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def lista_cargos():
    estado = request.args.get('estado')
    cargos = Cargo.get_all(estado=estado)
    return render_template('cargos/lista.html', cargos=cargos, estado_filtro=estado)

@app.route('/cargos/nuevo', methods=['GET', 'POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def nuevo_cargo():
    form = CargoForm()
    form.id_sucursal.choices = _sucursales_choices()

    if form.validate_on_submit():
        try:
            cargo = Cargo(
                nombre=form.nombre.data,
                descripcion=form.descripcion.data,
                departamento=form.departamento.data,
                salario_minimo=form.salario_minimo.data,
                salario_maximo=form.salario_maximo.data,
                tipo_contrato=form.tipo_contrato.data,
                id_sucursal=form.id_sucursal.data,
                estado=form.estado.data,
                fecha_cierre=form.fecha_cierre.data
            )
            cargo.save()
            flash('✅ Vacante creada exitosamente', 'success')
            return redirect(url_for('lista_cargos'))
        except Exception as e:
            logger.exception('Error inesperado en la vista')
            flash(f'❌ Error al crear vacante: {str(e)}', 'error')
            return render_template('cargos/formulario.html', form=form, titulo='Nueva Vacante')
    else:
        if request.method == 'POST':
            for field_name, field_errors in form.errors.items():
                for error in field_errors:
                    flash(f'Error en {field_name}: {error}', 'error')
    
    return render_template('cargos/formulario.html', form=form, titulo='Nueva Vacante')

@app.route('/cargos/<int:id>/editar', methods=['GET', 'POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def editar_cargo(id):
    cargo = Cargo.get_by_id(id)
    if not cargo:
        flash('Vacante no encontrada', 'error')
        return redirect(url_for('lista_cargos'))
    
    if cargo.fecha_cierre and isinstance(cargo.fecha_cierre, str):
        try:
            cargo.fecha_cierre = datetime.strptime(cargo.fecha_cierre, '%Y-%m-%d').date()
        except ValueError:
            cargo.fecha_cierre = None
    
    form = CargoForm(obj=cargo)
    form.id_sucursal.choices = _sucursales_choices()
    if form.validate_on_submit():
        cargo.nombre = form.nombre.data
        cargo.descripcion = form.descripcion.data
        cargo.departamento = form.departamento.data
        cargo.salario_minimo = form.salario_minimo.data
        cargo.salario_maximo = form.salario_maximo.data
        cargo.tipo_contrato = form.tipo_contrato.data
        cargo.id_sucursal = form.id_sucursal.data
        cargo.estado = form.estado.data
        cargo.fecha_cierre = form.fecha_cierre.data
        cargo.save()
        flash('✅ Vacante actualizada exitosamente', 'success')
        return redirect(url_for('lista_cargos'))
    
    return render_template('cargos/formulario.html', form=form, titulo='Editar Vacante', cargo=cargo)

@app.route('/cargos/<int:id>/desactivar', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def desactivar_cargo(id):
    """Desactiva un cargo (cambia estado a Inactivo)"""
    cargo = Cargo.get_by_id(id)
    if cargo:
        cargo.estado = 'Inactivo'
        cargo.save()
        flash('🗑️ Vacante desactivada', 'info')
    return redirect(url_for('lista_cargos'))

@app.route('/cargos/<int:id>/activar', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def activar_cargo(id):
    """Activa un cargo (cambia estado a Activo)"""
    cargo = Cargo.get_by_id(id)
    if cargo:
        cargo.estado = 'Activo'
        cargo.save()
        flash('✅ Vacante activada', 'success')
    return redirect(url_for('lista_cargos'))

@app.route('/cargos/<int:id>/eliminar', methods=['POST'])
@login_required
@require_role(['admin'])  # SOLO ADMIN puede eliminar completamente
def eliminar_cargo(id):
    """Elimina completamente un cargo de la base de datos (solo admin)"""
    cargo = Cargo.get_by_id(id)
    if cargo:
        try:
            # Verificar si hay postulaciones asociadas
            with db.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('SELECT COUNT(*) as count FROM postulaciones WHERE id_cargo = %s', (cargo.id_cargo,))
                result = cursor.fetchone()
                
                if result['count'] > 0:
                    flash(f'❌ No se puede eliminar la vacante porque tiene {result["count"]} postulaciones asociadas', 'error')
                    return redirect(url_for('lista_cargos'))
                
                # Eliminar el cargo
                cargo.delete()
                flash('🗑️ Vacante eliminada permanentemente de la base de datos', 'success')
        except Exception as e:
            flash(f'❌ Error al eliminar vacante: {str(e)}', 'error')
    return redirect(url_for('lista_cargos'))

# ============ RUTAS CANDIDATOS ============
@app.route('/candidatos')
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def lista_candidatos():
    form_busqueda = BusquedaCandidatoForm(request.args)
    activo = request.args.get('activo', '1') == '1'
    page = request.args.get('page', 1, type=int)
    per_page = 5
    busqueda = request.args.get('busqueda', '').strip() #capturar busqueda
    disponibilidad = request.args.get('disponibilidad', '').strip() #
    
    paginated_data = Candidato.get_paginated(
        page=page, 
        per_page=per_page, 
        activo=activo, 
        busqueda=busqueda, 
        disponibilidad=disponibilidad
    )

    telefonos = _telefonos_por_cedula(
        [candidato.cedula for candidato in paginated_data['candidatos']])

    return render_template('candidatos/lista.html', 
                         **paginated_data,
                         form_busqueda=form_busqueda,
                         activo=activo,
                         busqueda=busqueda,
                         disponibilidad=disponibilidad,
                         telefonos=telefonos)

@app.route('/candidato/actualizar-perfil', methods=['GET', 'POST'])
@login_required
@require_role(['candidato'])
def actualizar_perfil_candidato():
    """Permite al candidato actualizar su perfil completo"""
    # Obtener candidato por email del usuario actual
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM candidatos WHERE email = %s', (current_user.email,))
        result = cursor.fetchone()
    
    if not result:
        flash('No se encontró tu perfil de candidato', 'error')
        return redirect(url_for('index'))
    
    candidato = Candidato.from_row(result)
    
    # Cargar referencias y experiencias existentes
    referencias = []
    experiencias = []
    
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT id, nombre, telefono, relacion, descripcion 
            FROM referencias_personales 
            WHERE cedula = %s 
            ORDER BY id
        ''', (candidato.cedula,))
        referencias = [Referencia.from_row(r) for r in cursor.fetchall()]
        
        cursor.execute('''
            SELECT id_experiencia, empresa, cargo, descripcion, fecha_inicio, fecha_fin, actual
            FROM experiencias 
            WHERE cedula = %s 
            ORDER BY id_experiencia
        ''', (candidato.cedula,))
        experiencias = [Experiencia.from_row(r) for r in cursor.fetchall()]
    
    form = CandidatoForm(obj=candidato)
    form.id_cargo.choices = _cargos_choices()
    
    # Pre-llenar el formulario con los datos del candidato
    if request.method == 'GET':
        form.cedula.data = candidato.cedula
        form.nombre.data = candidato.nombre
        form.apellido.data = candidato.apellido
        form.email.data = candidato.email
        form.resumen.data = candidato.resumen
        form.habilidades.data = ', '.join(candidato.habilidades) if candidato.habilidades else ''
        form.direccion.data = candidato.direccion
        form.disponibilidad.data = candidato.disponibilidad
        form.salario_esperado.data = candidato.salario_esperado
    
    if request.method == 'POST':
        if form.validate_on_submit():
            try:
                # Actualizar datos del candidato
                candidato.nombre = form.nombre.data
                candidato.apellido = form.apellido.data
                candidato.resumen = form.resumen.data
                candidato.habilidades = [h.strip() for h in form.habilidades.data.split(',')] if form.habilidades.data else []
                candidato.direccion = form.direccion.data
                candidato.disponibilidad = form.disponibilidad.data
                candidato.salario_esperado = form.salario_esperado.data or 0.0
                
                candidato.save()
                
                # Eliminar referencias y experiencias antiguas para reemplazarlas
                with db.get_connection() as conn:
                    cursor = conn.cursor()
                    cursor.execute('DELETE FROM referencias_personales WHERE cedula = %s', (candidato.cedula,))
                    cursor.execute('DELETE FROM experiencias WHERE cedula = %s', (candidato.cedula,))
                
                # Guardar referencias
                for i in range(3):
                    if request.form.get(f'ref_{i}-nombre_completo'):
                        ref = Referencia(
                            cedula=candidato.cedula,
                            nombre=request.form.get(f'ref_{i}-nombre_completo'),
                            telefono=request.form.get(f'ref_{i}-telefono'),
                            relacion=request.form.get(f'ref_{i}-tipo_referencia', 'Amigo'),
                            descripcion=request.form.get(f'ref_{i}-contestacion', 'No aplica')
                        )
                        ref.save()
                
                # Guardar experiencias
                for i in range(3):
                    if request.form.get(f'exp_{i}-empresa'):
                        fecha_inicio = request.form.get(f'exp_{i}-fecha_inicio')
                        fecha_fin = request.form.get(f'exp_{i}-fecha_fin') or None
                        
                        exp = Experiencia(
                            cedula=candidato.cedula,
                            empresa=request.form.get(f'exp_{i}-empresa'),
                            cargo=request.form.get(f'exp_{i}-cargo'),
                            fecha_inicio=datetime.strptime(fecha_inicio, '%Y-%m-%d').date() if fecha_inicio else None,
                            fecha_fin=datetime.strptime(fecha_fin, '%Y-%m-%d').date() if fecha_fin else None,
                            actual=request.form.get(f'exp_{i}-actual') == 'y',
                            descripcion=request.form.get(f'exp_{i}-descripcion', '')
                        )
                        exp.save()
                
                flash('✅ Perfil actualizado exitosamente', 'success')
                return redirect(url_for('cargos_candidato'))
                
            except Exception as e:
                flash(f'Error al actualizar: {str(e)}', 'error')
    
    return render_template('candidato/actualizar_perfil.html', 
                         form=form, 
                         candidato=candidato,
                         referencias=referencias,
                         experiencias=experiencias,
                         titulo='Actualizar Mi Perfil')

@app.route('/candidatos/<string:cedula>')
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def detalle_candidato(cedula):
    candidato = Candidato.get_by_cedula(cedula)
    if not candidato:
        flash('Candidato no encontrado', 'error')
        return redirect(url_for('lista_candidatos'))
    
    # Cargar postulaciones del candidato
    postulaciones = Postulacion.get_por_candidato(cedula)
    
    return render_template('candidatos/detalle.html',
                           candidato=candidato,
                           postulaciones=postulaciones,
                           telefono=_telefono_candidato(cedula),
                           estudios=_estudios_candidato(cedula))

@app.route('/candidatos/nuevo', methods=['GET', 'POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def nuevo_candidato():
    form = CandidatoForm()
    form.id_cargo.choices = _cargos_choices()
    
    # Crear formularios de referencias y experiencias (3 cada uno)
    referencias_forms = [ReferenciaForm(prefix=f'ref_{i}') for i in range(3)]
    experiencias_forms = [ExperienciaForm(prefix=f'exp_{i}') for i in range(3)]
    
    if form.validate_on_submit():
        try:
            # Crear candidato
            candidato = Candidato(
                cedula=form.cedula.data,
                nombre=form.nombre.data,
                apellido=form.apellido.data,
                email=form.email.data,
                resumen=form.resumen.data,
                habilidades=[h.strip() for h in form.habilidades.data.split(',')] if form.habilidades.data else [],
                experiencia_anos=form.experiencia_anos.data or 0,
                direccion=form.direccion.data,
                disponibilidad=form.disponibilidad.data,
                salario_esperado=form.salario_esperado.data or 0.0
            )
            candidato.save()
            
            # Guardar referencias
            for i in range(3):
                if request.form.get(f'ref_{i}-nombre_completo'):
                    ref = Referencia(
                        cedula=form.cedula.data,
                        nombre=request.form.get(f'ref_{i}-nombre_completo'),
                        telefono=request.form.get(f'ref_{i}-telefono'),
                        relacion=request.form.get(f'ref_{i}-tipo_referencia', 'Amigo'),
                        descripcion=request.form.get(f'ref_{i}-contestacion', 'No aplica')
                    )
                    ref.save()
            
            # Guardar experiencias
            for i in range(3):
                if request.form.get(f'exp_{i}-empresa'):
                    fecha_inicio = request.form.get(f'exp_{i}-fecha_inicio')
                    fecha_fin = request.form.get(f'exp_{i}-fecha_fin') or None
                    
                    exp = Experiencia(
                        cedula=form.cedula.data,
                        empresa=request.form.get(f'exp_{i}-empresa'),
                        cargo=request.form.get(f'exp_{i}-cargo'),
                        fecha_inicio=datetime.strptime(fecha_inicio, '%Y-%m-%d').date() if fecha_inicio else None,
                        fecha_fin=datetime.strptime(fecha_fin, '%Y-%m-%d').date() if fecha_fin else None,
                        actual=request.form.get(f'exp_{i}-actual') == 'y',
                        descripcion=request.form.get(f'exp_{i}-descripcion', '')
                    )
                    exp.save()
            
            # Manejar archivo de currículum
            _guardar_curriculum(request.files.get('curriculum'), candidato.cedula)
            
            # Crear postulación automática
            postulacion = Postulacion(
                cedula=form.cedula.data,
                id_cargo=form.id_cargo.data,
                estado='recibido',
                fuente_reclutamiento='Web corporativa'
            )
            postulacion.save()
            
            flash('✅ Candidato registrado exitosamente', 'success')
            return redirect(url_for('lista_candidatos'))
            
        except Exception as e:
            flash(f'Error al guardar: {str(e)}', 'error')
    
    return render_template('candidatos/formulario.html', 
                         form=form, 
                         referencias_forms=referencias_forms,
                         experiencias_forms=experiencias_forms,
                         titulo='Nuevo Candidato')

@app.route('/candidatos/<string:cedula>/editar', methods=['GET', 'POST'])
@login_required
@require_role(['admin', 'reclutador'])
def editar_candidato(cedula):
    candidato = Candidato.get_by_cedula(cedula)
    if not candidato:
        flash('Candidato no encontrado', 'error')
        return redirect(url_for('lista_candidatos'))
    
    # Cargar referencias y experiencias existentes
    referencias = []
    experiencias = []
    
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT id, nombre, telefono, relacion, descripcion 
            FROM referencias_personales 
            WHERE cedula = %s 
            ORDER BY id
        ''', (candidato.cedula,))
        referencias = [Referencia.from_row(r) for r in cursor.fetchall()]
        
        cursor.execute('''
            SELECT id_experiencia, empresa, cargo, descripcion, fecha_inicio, fecha_fin, actual
            FROM experiencias 
            WHERE cedula = %s 
            ORDER BY id_experiencia
        ''', (candidato.cedula,))
        experiencias = [Experiencia.from_row(r) for r in cursor.fetchall()]
    
    # Crear formularios de referencias y experiencias (3 cada uno)
    referencias_forms = [ReferenciaForm(prefix=f'ref_{i}') for i in range(3)]
    experiencias_forms = [ExperienciaForm(prefix=f'exp_{i}') for i in range(3)]
    
    form = CandidatoForm(obj=candidato)
    form.id_cargo.choices = _cargos_choices()
    
    if request.method == 'POST':
        if form.validate_on_submit():
            # Actualizar datos del candidato
            candidato.nombre = form.nombre.data
            candidato.apellido = form.apellido.data
            candidato.email = form.email.data
            candidato.resumen = form.resumen.data
            candidato.habilidades = [h.strip() for h in form.habilidades.data.split(',')] if form.habilidades.data else []
            candidato.experiencia_anos = form.experiencia_anos.data or 0
            candidato.direccion = form.direccion.data
            candidato.disponibilidad = form.disponibilidad.data
            candidato.salario_esperado = form.salario_esperado.data or 0.0
            
            candidato.save()
            
            # Eliminar referencias y experiencias antiguas para reemplazarlas
            with db.get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute('DELETE FROM referencias_personales WHERE cedula = %s', (candidato.cedula,))
                cursor.execute('DELETE FROM experiencias WHERE cedula = %s', (candidato.cedula,))
            
            # Guardar referencias
            for i in range(3):
                if request.form.get(f'ref_{i}-nombre_completo'):
                    ref = Referencia(
                        cedula=candidato.cedula,
                        nombre=request.form.get(f'ref_{i}-nombre_completo'),
                        telefono=request.form.get(f'ref_{i}-telefono'),
                        relacion=request.form.get(f'ref_{i}-tipo_referencia', 'Amigo'),
                        descripcion=request.form.get(f'ref_{i}-contestacion', 'No aplica')
                    )
                    ref.save()
            
            # Guardar experiencias
            for i in range(3):
                if request.form.get(f'exp_{i}-empresa'):
                    fecha_inicio = request.form.get(f'exp_{i}-fecha_inicio')
                    fecha_fin = request.form.get(f'exp_{i}-fecha_fin') or None
                    
                    exp = Experiencia(
                        cedula=candidato.cedula,
                        empresa=request.form.get(f'exp_{i}-empresa'),
                        cargo=request.form.get(f'exp_{i}-cargo'),
                        fecha_inicio=datetime.strptime(fecha_inicio, '%Y-%m-%d').date() if fecha_inicio else None,
                        fecha_fin=datetime.strptime(fecha_fin, '%Y-%m-%d').date() if fecha_fin else None,
                        actual=request.form.get(f'exp_{i}-actual') == 'y',
                        descripcion=request.form.get(f'exp_{i}-descripcion', '')
                    )
                    exp.save()
            
            flash('✅ Candidato actualizado exitosamente', 'success')
            return redirect(url_for('detalle_candidato', cedula=cedula))
    
    return render_template('candidatos/formulario.html', 
                         form=form, 
                         referencias_forms=referencias_forms,
                         experiencias_forms=experiencias_forms,
                         candidato=candidato,
                         referencias=referencias,
                         experiencias=experiencias,
                         titulo='Editar Candidato')

@app.route('/candidatos/<string:cedula>/desactivar', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador'])
def desactivar_candidato(cedula):
    """Desactiva un candidato (solo cambia estado activo)"""
    candidato = Candidato.get_by_cedula(cedula)
    if candidato:
        candidato.activo = False
        candidato.save()
        flash('🗑️ Candidato desactivado', 'info')
    return redirect(url_for('lista_candidatos'))

@app.route('/candidatos/<string:cedula>/activar', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador'])
def activar_candidato(cedula):
    """Activa un candidato (solo cambia estado activo)"""
    candidato = Candidato.get_by_cedula(cedula)
    if candidato:
        candidato.activo = True
        candidato.save()
        flash('✅ Candidato activado', 'success')
    return redirect(url_for('lista_candidatos'))

@app.route('/candidatos/<string:cedula>/eliminar', methods=['POST'])
@login_required
@require_role(['admin'])  # SOLO ADMIN puede eliminar completamente
def eliminar_candidato(cedula):
    """Elimina completamente un candidato de la base de datos (solo admin)"""
    candidato = Candidato.get_by_cedula(cedula)
    if candidato:
        try:
            # Eliminar referencias, experiencias, postulaciones y luego el candidato
            with db.get_connection() as conn:
                cursor = conn.cursor()
                
                # Eliminar referencias personales
                cursor.execute('DELETE FROM referencias_personales WHERE cedula = %s', (candidato.cedula,))
                
                # Eliminar experiencias
                cursor.execute('DELETE FROM experiencias WHERE cedula = %s', (candidato.cedula,))
                
                # Eliminar postulaciones
                cursor.execute('DELETE FROM postulaciones WHERE cedula = %s', (candidato.cedula,))
                
                # Eliminar documentos
                cursor.execute('DELETE FROM documentos WHERE cedula = %s', (candidato.cedula,))
                
                # Finalmente eliminar el candidato
                cursor.execute('DELETE FROM candidatos WHERE cedula = %s', (candidato.cedula,))
                
                conn.commit()
            
            flash('🗑️ Candidato eliminado permanentemente de la base de datos', 'success')
        except Exception as e:
            flash(f'❌ Error al eliminar candidato: {str(e)}', 'error')
    return redirect(url_for('lista_candidatos'))

# ============ RUTAS POSTULACIONES ============
@app.route('/postulaciones')
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def lista_postulaciones():
    estado = request.args.get('estado')
    page = int(request.args.get('page', 1))
    per_page = 10
    
    # Determinar qué postulaciones cargar
    if estado == 'Desactivadas':
        # Cargar postulaciones desactivadas
        postulaciones = Postulacion.get_desactivadas(page=page, per_page=per_page)
        total_postulaciones = Postulacion.get_total_desactivadas()
    else:
        # Cargar postulaciones activas (con o sin filtro de estado)
        postulaciones = Postulacion.get_all(estado=estado, page=page, per_page=per_page)
        total_postulaciones = Postulacion.get_total_count(estado=estado)
    
    # Calcular información de paginación
    total_pages = (total_postulaciones + per_page - 1) // per_page
    has_prev = page > 1
    has_next = page < total_pages
    
    return render_template('postulaciones/lista.html', 
                         postulaciones=postulaciones,
                         estado_filtro=estado,
                         current_page=page,
                         total_pages=total_pages,
                         has_prev=has_prev,
                         has_next=has_next,
                         total_postulaciones=total_postulaciones)

@app.route('/postulaciones/nueva', methods=['GET', 'POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def nueva_postulacion():
    form = PostulacionForm()
    form.id_cargo.choices = _cargos_choices()
    form.estado.choices = _estados_choices()
    if form.validate_on_submit():
        postulacion = Postulacion(
            cedula=form.cedula.data,
            id_cargo=form.id_cargo.data,
            estado=form.estado.data,
            fuente_reclutamiento=form.fuente_reclutamiento.data,
            notas=form.notas.data,
            puntaje_evaluacion=form.puntaje_evaluacion.data
        )
        try:
            postulacion.save()
            flash('✅ Postulación registrada exitosamente', 'success')
            return redirect(url_for('lista_postulaciones'))
        except Exception as e:
            flash(f'Error: El candidato ya está postulado a este cargo', 'error')
    
    return render_template('postulaciones/formulario.html', form=form, titulo='Nueva Postulación')

@app.route('/postulaciones/<int:id>')
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def detalle_postulacion(id):
    postulacion = Postulacion.get_by_id(id)
    if not postulacion:
        flash('Postulación no encontrada', 'error')
        return redirect(url_for('lista_postulaciones'))
    
    siguientes_estados = EstadoPipeline.get_siguientes_estados(postulacion.estado)
    return render_template('postulaciones/detalle.html', 
                         postulacion=postulacion,
                         siguientes_estados=siguientes_estados,
                         telefono=_telefono_candidato(postulacion.cedula))

@app.route('/postulaciones/<int:id>/editar', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def editar_postulacion(id):
    """Edita notas y puntaje de una postulación"""
    postulacion = Postulacion.get_by_id(id)
    if not postulacion:
        flash('Postulación no encontrada', 'error')
        return redirect(url_for('lista_postulaciones'))
    
    # Actualizar notas y puntaje
    notas = request.form.get('notas', '').strip()
    puntaje_evaluacion = request.form.get('puntaje_evaluacion')
    
    postulacion.notas = notas if notas else None
    postulacion.puntaje_evaluacion = float(puntaje_evaluacion) if puntaje_evaluacion and puntaje_evaluacion.strip() else None
    
    try:
        postulacion.save()
        flash('✅ Información de postulación actualizada exitosamente', 'success')
    except Exception as e:
        flash(f'❌ Error al actualizar la postulación: {str(e)}', 'error')
    
    return redirect(url_for('detalle_postulacion', id=id))

@app.route('/postulaciones/<int:id>/cambiar-estado', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def cambiar_estado_postulacion(id):
    postulacion = Postulacion.get_by_id(id)
    if not postulacion:
        return jsonify({'error': 'No encontrado'}), 404
    
    nuevo_estado = request.form.get('estado')
    if EstadoPipeline.puede_transicionar(postulacion.estado, nuevo_estado):
        postulacion.estado = nuevo_estado
        postulacion.save()
        flash(f'Estado actualizado a: {nuevo_estado}', 'success')
    else:
        flash('Transición de estado no válida', 'error')
    
    return redirect(url_for('detalle_postulacion', id=id))

@app.route('/postulaciones/<int:id>/desactivar', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def desactivar_postulacion(id):
    """Desactiva una postulación (cambia activo a False)"""
    postulacion = Postulacion.get_by_id(id)
    if postulacion:
        postulacion.activo = False
        postulacion.save()
        flash('🗑️ Postulación desactivada', 'info')
    return redirect(url_for('lista_postulaciones'))

@app.route('/postulaciones/<int:id>/activar', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def activar_postulacion(id):
    """Activa una postulación (cambia activo a True)"""
    postulacion = Postulacion.get_by_id(id)
    if postulacion:
        postulacion.activo = True
        postulacion.save()
        flash('✅ Postulación activada', 'success')
    return redirect(url_for('lista_postulaciones'))

@app.route('/postulaciones/<int:id>/eliminar', methods=['POST'])
@login_required
@require_role(['admin'])  # SOLO ADMIN puede eliminar completamente
def eliminar_postulacion(id):
    """Elimina completamente una postulación de la base de datos (solo admin)"""
    postulacion = Postulacion.get_by_id(id)
    if postulacion:
        if postulacion.delete():
            flash('🗑️ Postulación eliminada permanentemente de la base de datos', 'success')
        else:
            flash('❌ Error al eliminar la postulación', 'error')
    else:
        flash('❌ Postulación no encontrada', 'error')
    return redirect(url_for('lista_postulaciones'))


# ============ DESCARGA DE DOCUMENTOS (CVs) ============
@app.route('/documentos/<int:id_documento>/descargar')
@login_required
def descargar_documento(id_documento):
    """Descarga autenticada de un documento almacenado en UPLOAD_FOLDER."""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            '''
            SELECT id_documento, cedula, nombre_archivo, ruta_archivo
              FROM documentos
             WHERE id_documento = %s
            ''',
            (id_documento,),
        )
        documento = cursor.fetchone()

    if not documento:
        abort(404)

    if current_user.rol_nombre not in ('admin', 'reclutador', 'gerente'):
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT cedula FROM candidatos WHERE email = %s LIMIT 1',
                           (current_user.email,))
            propio = cursor.fetchone()
        if not propio or propio['cedula'] != documento['cedula']:
            abort(403)

    ruta_fisica = os.path.join(Config.UPLOAD_FOLDER, documento['ruta_archivo'])
    if not os.path.isfile(ruta_fisica):
        abort(404)

    return send_from_directory(
        Config.UPLOAD_FOLDER,
        documento['ruta_archivo'],
        as_attachment=True,
        download_name=documento['nombre_archivo'],
    )


# ============ RUTAS DE REPORTES PDF ============
@app.route('/reportes')
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def reportes():
    """Página principal de reportes"""
    # Obtener cargos activos para el filtro
    cargos = Cargo.get_all(estado='Activo')
    return render_template('reportes/index.html', cargos=cargos)

@app.route('/reportes/candidatos-pdf', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def reporte_candidatos_pdf():
    """Generar reporte PDF de candidatos"""
    try:
        id_cargo = request.form.get('id_cargo')
        cargo_nombre = "Todas las Vacantes"
        
        if id_cargo and id_cargo != '':
            cargo = Cargo.get_by_id(int(id_cargo))
            if cargo:
                cargo_nombre = f"{cargo.nombre} - {cargo.departamento}"
        
        # Usar la nueva clase ReportGenerator
        from report_generator import ReportGenerator, create_pdf_response
        
        buffer = ReportGenerator.generate_candidatos_por_vacante_report(
            id_cargo=int(id_cargo) if id_cargo else None,
            cargo_nombre=cargo_nombre
        )
        
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"reporte_candidatos_{timestamp}.pdf"
        
        response = create_pdf_response(buffer, filename)
        return response
        
    except Exception as e:
        flash(f'Error al generar reporte: {str(e)}', 'error')
        return redirect(url_for('reportes'))

@app.route('/reportes/estadisticas-pdf', methods=['POST'])
@login_required
@require_role(['admin', 'reclutador', 'gerente'])
def reporte_estadisticas_pdf():
    """Generar reporte PDF de estadísticas de postulaciones"""
    try:
        fecha_inicio = request.form.get('fecha_inicio')
        fecha_fin = request.form.get('fecha_fin')
        
        # Generar reporte de estadísticas
        buffer = report_generator.generate_estadisticas_postulaciones_report(
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_fin
        )
        
        # Crear nombre de archivo
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"reporte_estadisticas_{timestamp}.pdf"
        
        response = create_pdf_response(buffer, filename)
        if response is None:
            flash('Error: No se pudo generar el PDF. Verifique que la librería reportlab esté instalada.', 'error')
            return redirect(url_for('reportes'))
        
        return response
        
    except Exception as e:
        flash(f'Error al generar reporte: {str(e)}', 'error')
        return redirect(url_for('reportes'))

# ============ ADMINISTRACIÓN DE USUARIOS ============
@app.route('/admin/usuarios')
@login_required
@require_role(['admin'])
def lista_usuarios():
    """Lista todos los usuarios del sistema (solo administradores)"""
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT u.id_usuario, u.nombre_usuario, u.email, u.rol_id, u.activo, u.created_at,
                   r.nombre AS rol_nombre
            FROM usuarios u
            LEFT JOIN roles r ON r.id_rol = u.rol_id
            ORDER BY u.created_at DESC
        ''')
        usuarios = cursor.fetchall()
    
    return render_template('admin/usuarios_lista.html', usuarios=usuarios)

@app.route('/admin/usuarios/nuevo', methods=['GET', 'POST'])
@login_required
@require_role(['admin'])
def crear_usuario_admin():
    """Crear un nuevo usuario con cualquier rol (solo administradores)"""
    form = AdminUserForm()

    if form.validate_on_submit():
        # Validación adicional: verificar que las contraseñas coincidan
        if form.password.data != form.password_confirm.data:
            flash('Las contraseñas no coinciden. Por favor verifica e intenta nuevamente.', 'error')
            return render_template('admin/usuarios_crear.html', form=form)
        
        try:
            # Validación de seguridad: solo admin puede crear otros admins
            if form.rol.data == 1 and current_user.rol_id != 1:
                flash('Solo los administradores pueden crear otros administradores.', 'error')
                return render_template('admin/usuarios_crear.html', form=form)
            
            # Generar nombre_usuario automáticamente desde el email
            nombre_usuario = form.email.data.split('@')[0]
            
            # Si el nombre_usuario ya existe, agregar un sufijo
            contador = 1
            nombre_usuario_original = nombre_usuario
            with db.get_connection() as conn:
                cursor = conn.cursor()
                while True:
                    cursor.execute('SELECT id_usuario FROM usuarios WHERE nombre_usuario = %s', (nombre_usuario,))
                    if not cursor.fetchone():
                        break
                    nombre_usuario = f"{nombre_usuario_original}{contador}"
                    contador += 1
            
            usuario = Usuario(
                nombre_usuario=nombre_usuario,
                email=form.email.data,
                rol_id=form.rol.data,  # Permitir cualquier rol para administración
                activo=True
            )
            usuario.set_password(form.password.data)
            usuario.save()
            
            # Log de auditoría
            import logging
            logging.info(f"ADMIN {current_user.nombre_usuario} creó usuario {usuario.email} con rol {usuario.rol_id}")
            
            flash(f'Usuario "{usuario.email}" creado exitosamente con rol {form.rol.data}', 'success')
            return redirect(url_for('lista_usuarios'))
        except Exception as e:
            flash(f'Error al crear el usuario: {str(e)}', 'error')
    
    return render_template('admin/usuarios_crear.html', form=form)
# ============ HEALTH CHECK PARA RENDER ============
@app.route('/api/health')
def health_check():
    """Endpoint para verificar que la app está viva (usado por Render)"""
    try:
        # Health check ultra simple sin dependencias
        import time
        return jsonify({
            'status': 'healthy',
            'timestamp': int(time.time()),
            'service': 'reclutamiento-web',
            'version': '1.0.0',
            'environment': os.environ.get('FLASK_ENV', 'unknown')
        }), 200
    except Exception as e:
        # Si algo falla, responder con error pero con código 200 para no detener el deploy
        import time
        return jsonify({
            'status': 'unhealthy',
            'timestamp': int(time.time()),
            'service': 'reclutamiento-web',
            'error': str(e),
            'environment': os.environ.get('FLASK_ENV', 'unknown')
        }), 200

if __name__ == '__main__':
    # Configuración para desarrollo local
    app.run(debug=Config.DEBUG, host=Config.HOST, port=Config.PORT)
else:
    # Configuración para producción (Render.com)
    # Render establece las variables de entorno automáticamente
    # La aplicación será servida por Gunicorn, no por Flask directamente
    pass
