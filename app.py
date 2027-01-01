from flask import (Flask, render_template, request, redirect, url_for, flash,
                   jsonify, abort, send_from_directory, session)
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from flask_mail import Mail, Message
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash
from werkzeug.utils import secure_filename
from config import Config
from database import db
from report_generator import report_generator, create_pdf_response
from models import (Cargo, Candidato, Postulacion, EstadisticasRRHH, Usuario,
                    Referencia, Experiencia, EstadoPipeline, PasswordReset)
from forms import CargoForm, CandidatoForm, CandidatoRegistroForm, PostulacionForm, BusquedaCandidatoForm, LoginForm, RegisterForm, AdminUserForm, ReferenciaForm, ExperienciaForm, RecuperarForm, RestablecerForm
from utils import formatear_fecha, calcular_match
from datetime import datetime
from urllib.parse import urlparse
from uuid import uuid4
import hashlib
import logging
import os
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


def _guardar_curriculum(curriculum_file, cedula):
    """
    Guarda el PDF en Config.UPLOAD_FOLDER con nombre uuid4().hex + '.pdf' y
    registra la fila en `documentos` (id_postulacion NULL = CV de perfil).

    Compensación: si la transacción falla, borra el archivo físico.
    Devuelve el nombre del archivo en disco, o None si no se subió nada.
    """
    if not curriculum_file or not curriculum_file.filename:
        return None
    if not curriculum_file.filename.lower().endswith('.pdf'):
        raise ValueError('Solo se permiten archivos PDF')

    curriculum_file.seek(0, os.SEEK_END)
    file_size = curriculum_file.tell()
    curriculum_file.seek(0)
    if file_size > Config.MAX_CONTENT_LENGTH:
        raise ValueError('El archivo debe pesar menos de 5 MB')

    nombre_original = secure_filename(curriculum_file.filename)
    nombre_disco = f"{uuid4().hex}.pdf"
    os.makedirs(Config.UPLOAD_FOLDER, exist_ok=True)
    ruta_fisica = os.path.join(Config.UPLOAD_FOLDER, nombre_disco)

    curriculum_file.save(ruta_fisica)
    try:
        with db.get_connection() as conn:
            cursor = conn.cursor()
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

@app.route('/completar-perfil', methods=['GET', 'POST'])
@login_required
@require_role(['candidato'])
def completar_perfil_candidato():
    """Formulario unificado para que un candidato complete su perfil"""
    form = CandidatoRegistroForm()
    
    # Crear formularios de referencias y experiencias (3 cada uno)
    referencias_forms = [ReferenciaForm(prefix=f'ref_{i}') for i in range(3)]
    experiencias_forms = [ExperienciaForm(prefix=f'exp_{i}') for i in range(3)]
    
    # Verificar si el usuario ya tiene un perfil
    candidato = None
    referencias = []
    experiencias = []
    
    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM candidatos WHERE email = %s', (current_user.email,))
        resultado = cursor.fetchone()
        if resultado:
            candidato = Candidato.from_row(resultado)
            
            # Cargar referencias existentes
            cursor.execute('''
                SELECT id, nombre, telefono, relacion, descripcion 
                FROM referencias_personales 
                WHERE cedula = %s 
                ORDER BY id
            ''', (candidato.cedula,))
            referencias = [Referencia.from_row(r) for r in cursor.fetchall()]
            
            # Cargar experiencias existentes
            cursor.execute('''
                SELECT id_experiencia, empresa, cargo, descripcion, fecha_inicio, fecha_fin, actual
                FROM experiencias 
                WHERE cedula = %s 
                ORDER BY id_experiencia
            ''', (candidato.cedula,))
            experiencias = [Experiencia.from_row(r) for r in cursor.fetchall()]
            
            # Pre-llenar el formulario con los datos del candidato
            if candidato and request.method == 'GET':
                form.cedula.data = candidato.cedula
                form.nombre.data = candidato.nombre
                form.apellido.data = candidato.apellido
                form.direccion.data = candidato.direccion
                form.resumen.data = candidato.resumen
                form.habilidades.data = ', '.join(candidato.habilidades) if candidato.habilidades else ''
                form.experiencia_anos.data = candidato.experiencia_anos
                form.disponibilidad.data = candidato.disponibilidad
                form.salario_esperado.data = candidato.salario_esperado
    
    if request.method == 'POST':
        if form.validate_on_submit():
            try:
                # Crear o actualizar candidato
                if not candidato:
                    candidato = Candidato(
                        cedula=form.cedula.data,
                        nombre=form.nombre.data,
                        apellido=form.apellido.data,
                        email=current_user.email,
                        resumen=form.resumen.data,
                        habilidades=[h.strip() for h in form.habilidades.data.split(',')] if form.habilidades.data else [],
                        experiencia_anos=form.experiencia_anos.data or 0,
                        direccion=form.direccion.data,
                        disponibilidad=form.disponibilidad.data,
                        salario_esperado=form.salario_esperado.data or 0.0
                    )
                else:
                    # Actualizar datos existentes
                    candidato.nombre = form.nombre.data
                    candidato.apellido = form.apellido.data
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
                
                # Manejar archivo de currículum
                _guardar_curriculum(request.files.get('curriculum'), candidato.cedula)
                
                flash(' Perfil de candidato completado exitosamente', 'success')
                siguiente = _destino_seguro()
                if siguiente:
                    return redirect(siguiente)
                return redirect(url_for('vacantes_publicas'))
                
            except Exception as e:
                flash(f'Error al guardar: {str(e)}', 'error')
        else:
            # Mostrar errores de validación si existen
            for field_name, field_errors in form.errors.items():
                for error in field_errors:
                    flash(f'Error en {field_name}: {error}', 'error')
    
    return render_template('candidato/completar_perfil.html', 
                         form=form, 
                         referencias_forms=referencias_forms,
                         experiencias_forms=experiencias_forms,
                         candidato=candidato,
                         referencias=referencias,
                         experiencias=experiencias,
                         titulo='Completar Perfil')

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
    
    return render_template('candidatos/lista.html', 
                         **paginated_data,
                         form_busqueda=form_busqueda,
                         activo=activo,
                         busqueda=busqueda,
                         disponibilidad=disponibilidad)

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
    
    return render_template('candidatos/detalle.html', candidato=candidato, postulaciones=postulaciones)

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
                         siguientes_estados=siguientes_estados)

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
