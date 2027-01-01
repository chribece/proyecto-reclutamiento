from flask_wtf import FlaskForm
from wtforms import StringField, TextAreaField, SelectField, FloatField, IntegerField, DateField, EmailField, BooleanField, PasswordField
from wtforms.validators import DataRequired, Email, Optional, NumberRange, Length, Regexp, EqualTo, ValidationError

# Disponibilidad del candidato: fuente unica (la usan el panel y el asistente).
DISPONIBILIDAD_CHOICES = (
    ('Inmediata', 'Inmediata'),
    ('2 semanas', '2 semanas'),
    ('1 mes', '1 mes'),
    ('Más de 1 mes', 'Más de 1 mes'),
)


class LoginForm(FlaskForm):
    """Formulario para login de usuarios"""
    email = StringField('Email o Nombre de Usuario', validators=[
        DataRequired(message='Email o nombre de usuario es obligatorio')
    ])
    password = PasswordField('Contraseña', validators=[
        DataRequired(message='La contraseña es obligatoria'),
        Length(min=6, message='La contraseña debe tener al menos 6 caracteres')
    ])

    def validate_email(self, field):
        from models import Usuario
        # Buscar por email O nombre_usuario
        usuario = Usuario.get_by_email_or_username(field.data)
        if not usuario:
            raise ValidationError('Usuario/email o contraseña incorrectos')


class RegisterForm(FlaskForm):
    """Formulario para registro de nuevos usuarios"""
    email = EmailField('Correo Electrónico', validators=[
        DataRequired(message='El email es obligatorio'),
        Email(message='Email inválido')
    ])
    password = PasswordField('Contraseña', validators=[
        DataRequired(message='La contraseña es obligatoria'),
        Length(min=8, message='La contraseña debe tener al menos 8 caracteres')
    ])
    password_confirm = PasswordField('Confirmar Contraseña', validators=[
        DataRequired(message='Debe confirmar la contraseña'),
        EqualTo('password', message='Las contraseñas no coinciden')
    ])
    acepto_datos = BooleanField('Acepto la política de tratamiento de datos personales', validators=[
        DataRequired(message='Debes aceptar la política de tratamiento de datos personales')
    ])

    def validate_email(self, field):
        from models import Usuario
        if Usuario.get_by_email(field.data):
            raise ValidationError('Este correo ya tiene una cuenta.')


class AdminUserForm(RegisterForm):
    """Alta de usuarios desde el panel de administración: permite elegir rol.

    El registro público (RegisterForm) NO expone el rol: la ruta /registro
    fuerza siempre Candidato en el backend. La casilla de consentimiento de
    datos se redefine sin validadores porque esta plantilla no la muestra.
    """
    rol = SelectField('Rol', coerce=int, choices=[
        (1, 'Administrador'),
        (2, 'Reclutador'),
        (3, 'Gerente RRHH'),
        (4, 'Candidato')
    ], default=4, validators=[DataRequired()])

    acepto_datos = BooleanField('Acepto la política de tratamiento de datos personales')


class RecuperarForm(FlaskForm):
    """Solicitud de enlace de recuperación de contraseña"""
    email = EmailField('Correo Electrónico', validators=[
        DataRequired(message='El email es obligatorio'),
        Email(message='Email inválido')
    ])


class RestablecerForm(FlaskForm):
    """Nueva contraseña a partir de un enlace de recuperación"""
    password = PasswordField('Nueva contraseña', validators=[
        DataRequired(message='La contraseña es obligatoria'),
        Length(min=8, message='La contraseña debe tener al menos 8 caracteres')
    ])
    password_confirm = PasswordField('Confirmar contraseña', validators=[
        DataRequired(message='Debe confirmar la contraseña'),
        EqualTo('password', message='Las contraseñas no coinciden')
    ])


class CargoForm(FlaskForm):
    nombre = StringField('Nombre de la Vacante', validators=[
        DataRequired(message='El nombre es obligatorio'),
        Length(min=3, max=100)
    ])
    descripcion = TextAreaField('Descripción', validators=[Length(max=2000)])
    departamento = StringField('Departamento', validators=[DataRequired(), Length(min=2, max=50)])
    salario_minimo = FloatField('Salario Mínimo', validators=[Optional(), NumberRange(min=0)])
    salario_maximo = FloatField('Salario Máximo', validators=[Optional(), NumberRange(min=0)])
    tipo_contrato = SelectField('Tipo de Contrato', choices=[
        ('Tiempo completo', 'Tiempo completo'),
        ('Medio tiempo', 'Medio tiempo'),
        ('Freelance', 'Freelance'),
        ('Prácticas', 'Prácticas')
    ], validators=[DataRequired()])
    # Las opciones las inyecta la vista (ningún formulario consulta la BD)
    id_sucursal = SelectField('Sucursal', coerce=int, choices=[],
                              validators=[DataRequired(message='Debe seleccionar una sucursal')])
    estado = SelectField('Estado', choices=[
        ('Activo', 'Activo'),
        ('Pausado', 'Pausado'),
        ('Cerrado', 'Cerrado')
    ], default='Activo')
    fecha_cierre = DateField('Fecha de Cierre', validators=[Optional()], format='%Y-%m-%d')


class ReferenciaForm(FlaskForm):
    nombre = StringField('Nombre completo', validators=[DataRequired(), Length(max=100)])
    telefono = StringField('Teléfono', validators=[DataRequired(), Regexp(r'^\d{10}$', message='El teléfono debe tener máximo 10 dígitos numéricos'), Length(max=10)])
    relacion = StringField('Relación', validators=[Optional(), Length(max=50)])
    descripcion = StringField('Descripción', default='No aplica', validators=[Length(max=200)])


class ExperienciaForm(FlaskForm):
    empresa = StringField('Empresa', validators=[DataRequired(), Length(max=100)])
    cargo = StringField('Cargo', validators=[DataRequired(), Length(max=100)])
    fecha_inicio = DateField('Fecha inicio', validators=[DataRequired()], format='%Y-%m-%d')
    fecha_fin = DateField('Fecha fin', validators=[Optional()], format='%Y-%m-%d')
    actual = BooleanField('Trabajo actual')
    descripcion = TextAreaField('Descripción', validators=[Optional(), Length(max=500)])


class CandidatoForm(FlaskForm):
    # Datos personales
    cedula = StringField('Cédula (10 dígitos)', validators=[
        DataRequired(),
        Regexp(r'^\d{10}$', message='La cédula debe tener exactamente 10 dígitos numéricos')
    ])
    nombre = StringField('Nombre', validators=[DataRequired(), Length(min=2, max=50)])
    apellido = StringField('Apellido', validators=[DataRequired(), Length(min=2, max=50)])
    email = EmailField('Email', validators=[DataRequired(), Email()])

    # Vacante a aplicar (solo para administradores); las opciones las inyecta la vista
    id_cargo = SelectField('Vacante a la que aplica', coerce=int, choices=[],
                           validators=[Optional()])

    # Información profesional
    resumen = TextAreaField('Resumen Profesional', validators=[Optional(), Length(max=3000)])
    habilidades = StringField('Habilidades (separadas por coma)', validators=[Optional(), Length(max=500)])
    experiencia_anos = IntegerField('Años de Experiencia Total', validators=[Optional(), NumberRange(min=0, max=50)])
    direccion = StringField('Dirección de Domicilio', validators=[Optional(), Length(max=150)])
    disponibilidad = SelectField('Disponibilidad', choices=DISPONIBILIDAD_CHOICES,
                                 default='2 semanas')
    salario_esperado = FloatField('Salario Esperado', validators=[Optional(), NumberRange(min=0)])


class CandidatoRegistroForm(FlaskForm):
    """Formulario específico para registro de candidatos (sin vacante asociada)"""
    # Datos personales
    cedula = StringField('Cédula (10 dígitos)', validators=[
        DataRequired(),
        Regexp(r'^\d{10}$', message='La cédula debe tener exactamente 10 dígitos numéricos')
    ])
    nombre = StringField('Nombre', validators=[DataRequired(), Length(min=2, max=50)])
    apellido = StringField('Apellido', validators=[DataRequired(), Length(min=2, max=50)])
    email = EmailField('Email', validators=[Optional()])  # Hacer opcional para candidatos

    # Información profesional
    resumen = TextAreaField('Resumen Profesional', validators=[Optional(), Length(max=3000)])
    habilidades = StringField('Habilidades (separadas por coma)', validators=[Optional(), Length(max=500)])
    experiencia_anos = IntegerField('Años de Experiencia Total', validators=[Optional(), NumberRange(min=0, max=50)])
    direccion = StringField('Dirección de Domicilio', validators=[Optional(), Length(max=150)])
    disponibilidad = SelectField('Disponibilidad', choices=DISPONIBILIDAD_CHOICES,
                                 default='2 semanas')
    salario_esperado = FloatField('Salario Esperado', validators=[Optional(), NumberRange(min=0)])


class PostulacionForm(FlaskForm):
    cedula = StringField('Cédula Candidato', validators=[DataRequired(), Length(min=10, max=10)])
    # Las opciones de cargo y estado las inyecta la vista desde la BD
    id_cargo = SelectField('Cargo', coerce=int, choices=[], validators=[DataRequired()])
    estado = SelectField('Estado', coerce=str, choices=[], default='recibido',
                         validators=[DataRequired()])
    fuente_reclutamiento = SelectField('Fuente de Reclutamiento', choices=[
        ('', 'Seleccione una fuente...'),
        ('LinkedIn', 'LinkedIn'),
        ('Referido', 'Referido interno'),
        ('Web corporativa', 'Web corporativa'),
        ('Bolsa de empleo', 'Bolsa de empleo'),
        ('Otro', 'Otro')
    ], validators=[Optional()])
    notas = TextAreaField('Notas', validators=[Optional(), Length(max=2000)])
    puntaje_evaluacion = IntegerField('Puntaje (1-10)', validators=[Optional(), NumberRange(min=1, max=10)])


class BusquedaCandidatoForm(FlaskForm):
    query = StringField('Buscar', validators=[Optional()])
    habilidad = StringField('Habilidad', validators=[Optional()])
    experiencia_min = IntegerField('Exp. Mínima', validators=[Optional(), NumberRange(min=0)])
    disponibilidad = SelectField('Disponibilidad', choices=[
        ('', 'Todas'),
        ('Inmediata', 'Inmediata'),
        ('2 semanas', '2 semanas'),
        ('1 mes', '1 mes'),
        ('Más de 1 mes', 'Más de 1 mes')
    ], validators=[Optional()])
