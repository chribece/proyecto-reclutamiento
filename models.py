import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import psycopg2
from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from database import db

logger = logging.getLogger(__name__)


# Códigos del catálogo cat_estado_postulacion (minúsculas, sin tildes)
ESTADOS_POSTULACION = (
    'recibido',
    'en_revision',
    'entrevista_tecnica',
    'entrevista_rrhh',
    'oferta',
    'contratado',
    'rechazado',
    'descartado',
)

TRANSICIONES_ESTADO = {
    'recibido': ('en_revision', 'rechazado', 'descartado'),
    'en_revision': ('entrevista_tecnica', 'rechazado', 'descartado'),
    'entrevista_tecnica': ('entrevista_rrhh', 'rechazado', 'descartado'),
    'entrevista_rrhh': ('oferta', 'rechazado', 'descartado'),
    'oferta': ('contratado', 'rechazado'),
    'contratado': (),
    'rechazado': (),
    'descartado': (),
}


def _integrity_error(exc: psycopg2.IntegrityError) -> ValueError:
    """Traduce un IntegrityError de PostgreSQL (por pgcode) a un error de dominio."""
    code = getattr(exc, 'pgcode', None)
    diag = getattr(exc, 'diag', None)
    constraint = getattr(diag, 'constraint_name', None) or ''

    if code == '23505':
        if 'email' in constraint:
            return ValueError('El email ya está registrado')
        return ValueError('El registro ya existe (valor duplicado)')
    if code == '23503':
        return ValueError('Referencia inválida: el registro relacionado no existe')
    if code == '23502':
        return ValueError('Falta un valor obligatorio')
    return ValueError('Violación de integridad en la base de datos')


def _to_date(value):
    """Convierte una fecha en texto ISO a date (los drivers devuelven date nativo)."""
    if value and isinstance(value, str):
        try:
            return datetime.strptime(value, '%Y-%m-%d').date()
        except ValueError:
            return None
    return value


@dataclass
class Usuario(UserMixin):
    """Modelo para autenticación de usuarios"""
    id_usuario: Optional[int] = None
    nombre_usuario: str = ""
    email: str = ""
    password_hash: str = ""
    rol_id: int = 4  # 4 = candidato por defecto
    activo: bool = True
    created_at: Optional[datetime] = None
    ultimo_acceso: Optional[datetime] = None
    rol_nombre: str = "candidato"

    def get_id(self):
        """Requerido por Flask-Login"""
        return str(self.id_usuario)

    @classmethod
    def from_row(cls, row: Dict) -> 'Usuario':
        return cls(
            id_usuario=row.get('id_usuario'),
            nombre_usuario=row.get('nombre_usuario', ''),
            email=row.get('email', ''),
            password_hash=row.get('password_hash', ''),
            rol_id=row.get('rol_id', 4),
            activo=bool(row['activo']) if row.get('activo') is not None else True,
            created_at=row.get('created_at'),
            ultimo_acceso=row.get('ultimo_acceso'),
            rol_nombre=row.get('rol_nombre', 'candidato'),
        )

    def set_password(self, password: str):
        """Hash y guarda la contraseña"""
        self.password_hash = generate_password_hash(password, method='pbkdf2:sha256')

    def check_password(self, password: str) -> bool:
        """Verifica la contraseña"""
        return check_password_hash(self.password_hash, password)

    def save(self) -> int:
        """Guarda o actualiza el usuario. Devuelve id_usuario."""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            try:
                if self.id_usuario:
                    cursor.execute(
                        '''
                        UPDATE usuarios
                           SET nombre_usuario = %s,
                               email = %s,
                               password_hash = %s,
                               rol_id = %s,
                               activo = %s,
                               ultimo_acceso = now()
                         WHERE id_usuario = %s
                        ''',
                        (self.nombre_usuario, self.email, self.password_hash,
                         self.rol_id, self.activo, self.id_usuario),
                    )
                    return self.id_usuario

                cursor.execute(
                    '''
                    INSERT INTO usuarios (nombre_usuario, email, password_hash, rol_id, activo)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id_usuario
                    ''',
                    (self.nombre_usuario, self.email, self.password_hash,
                     self.rol_id, self.activo),
                )
                self.id_usuario = cursor.fetchone()['id_usuario']
                return self.id_usuario
            except psycopg2.IntegrityError as exc:
                raise _integrity_error(exc) from exc

    @classmethod
    def get_by_username(cls, nombre_usuario: str) -> Optional['Usuario']:
        """Obtiene usuario por nombre de usuario"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT u.*, r.nombre AS rol_nombre
                  FROM usuarios u
                  LEFT JOIN roles r ON u.rol_id = r.id_rol
                 WHERE u.nombre_usuario = %s AND u.activo = TRUE
                 LIMIT 1
                ''',
                (nombre_usuario,),
            )
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    @classmethod
    def get_by_email(cls, email: str) -> Optional['Usuario']:
        """Obtiene usuario por email"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT u.*, r.nombre AS rol_nombre
                  FROM usuarios u
                  LEFT JOIN roles r ON u.rol_id = r.id_rol
                 WHERE u.email = %s AND u.activo = TRUE
                 LIMIT 1
                ''',
                (email,),
            )
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    @classmethod
    def get_by_email_or_username(cls, credential: str) -> Optional['Usuario']:
        """Obtiene usuario por email O nombre_usuario - para flexibilidad en login"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT u.*, r.nombre AS rol_nombre
                  FROM usuarios u
                  LEFT JOIN roles r ON u.rol_id = r.id_rol
                 WHERE (u.email = %s OR u.nombre_usuario = %s) AND u.activo = TRUE
                 LIMIT 1
                ''',
                (credential, credential),
            )
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    @classmethod
    def get_by_id(cls, id_usuario: int) -> Optional['Usuario']:
        """Obtiene usuario por ID"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT u.*, r.nombre AS rol_nombre
                  FROM usuarios u
                  LEFT JOIN roles r ON u.rol_id = r.id_rol
                 WHERE u.id_usuario = %s AND u.activo = TRUE
                 LIMIT 1
                ''',
                (id_usuario,),
            )
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    def has_role(self, role_name: str) -> bool:
        """Verifica si el usuario tiene un rol específico"""
        return self.rol_nombre == role_name

    def is_admin(self) -> bool:
        return self.rol_nombre == 'admin'

    def is_reclutador(self) -> bool:
        return self.rol_nombre in ['admin', 'reclutador']

    def is_gerente(self) -> bool:
        return self.rol_nombre in ['admin', 'gerente']


@dataclass
class Cargo:
    id_cargo: Optional[int] = None
    nombre: str = ""
    descripcion: str = ""
    departamento: str = ""
    salario_minimo: float = 0.0
    salario_maximo: float = 0.0
    tipo_contrato: str = "Tiempo completo"
    id_sucursal: Optional[int] = None
    nombre_sucursal: str = ""
    estado: str = "Activo"
    fecha_creacion: Optional[datetime] = None
    fecha_cierre: Optional[date] = None

    @classmethod
    def from_row(cls, row: Dict) -> 'Cargo':
        return cls(
            id_cargo=row.get('id_cargo'),
            nombre=row.get('nombre', ''),
            descripcion=row.get('descripcion', ''),
            departamento=row.get('departamento', ''),
            salario_minimo=float(row.get('salario_minimo') or 0.0),
            salario_maximo=float(row.get('salario_maximo') or 0.0),
            tipo_contrato=row.get('tipo_contrato', 'Tiempo completo'),
            id_sucursal=row.get('id_sucursal'),
            nombre_sucursal=row.get('nombre_sucursal') or '',
            estado=row.get('estado', 'Activo'),
            fecha_creacion=row.get('fecha_creacion'),
            fecha_cierre=_to_date(row.get('fecha_cierre')),
        )

    def save(self) -> int:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            if self.id_cargo:
                cursor.execute(
                    '''
                    UPDATE cargos
                       SET nombre = %s, descripcion = %s, departamento = %s,
                           salario_minimo = %s, salario_maximo = %s, tipo_contrato = %s,
                           id_sucursal = %s, estado = %s, fecha_cierre = %s
                     WHERE id_cargo = %s
                    ''',
                    (self.nombre, self.descripcion, self.departamento,
                     self.salario_minimo, self.salario_maximo, self.tipo_contrato,
                     self.id_sucursal, self.estado, self.fecha_cierre, self.id_cargo),
                )
                return self.id_cargo

            cursor.execute(
                '''
                INSERT INTO cargos (nombre, descripcion, departamento, salario_minimo,
                                    salario_maximo, tipo_contrato, id_sucursal, estado, fecha_cierre)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id_cargo
                ''',
                (self.nombre, self.descripcion, self.departamento, self.salario_minimo,
                 self.salario_maximo, self.tipo_contrato, self.id_sucursal,
                 self.estado, self.fecha_cierre),
            )
            self.id_cargo = cursor.fetchone()['id_cargo']
            return self.id_cargo

    @classmethod
    def get_by_id(cls, id_cargo: int) -> Optional['Cargo']:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT c.*, s.nombre AS nombre_sucursal
                  FROM cargos c
                  LEFT JOIN sucursales s ON c.id_sucursal = s.id_sucursal
                 WHERE c.id_cargo = %s
                ''',
                (id_cargo,),
            )
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    @classmethod
    def get_all(cls, estado: Optional[str] = None) -> List['Cargo']:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            base = '''
                SELECT c.*, s.nombre AS nombre_sucursal
                  FROM cargos c
                  LEFT JOIN sucursales s ON c.id_sucursal = s.id_sucursal
            '''
            if estado:
                cursor.execute(base + ' WHERE c.estado = %s ORDER BY c.fecha_creacion DESC',
                               (estado,))
            else:
                cursor.execute(base + ' ORDER BY c.fecha_creacion DESC')
            return [cls.from_row(row) for row in cursor.fetchall()]

    def delete(self) -> bool:
        if not self.id_cargo:
            return False
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM cargos WHERE id_cargo = %s', (self.id_cargo,))
            return cursor.rowcount > 0

    def get_postulaciones_count(self) -> int:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT COUNT(*) AS count FROM postulaciones WHERE id_cargo = %s',
                           (self.id_cargo,))
            result = cursor.fetchone()
            return result['count'] if result else 0

    @property
    def id(self) -> Optional[int]:
        """Alias for id_cargo for compatibility with templates"""
        return self.id_cargo


@dataclass
class Candidato:
    cedula: str = ""
    nombre: str = ""
    apellido: str = ""
    email: str = ""
    resumen: str = ""
    habilidades: List[str] = field(default_factory=list)
    experiencia_anos: int = 0
    direccion: str = ""
    disponibilidad: str = "2 semanas"
    salario_esperado: float = 0.0
    fecha_registro: Optional[datetime] = None
    activo: bool = True

    @property
    def nombre_completo(self) -> str:
        return f"{self.nombre} {self.apellido}"

    @staticmethod
    def _parse_habilidades(raw) -> List[str]:
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
            return [str(parsed)]
        except (ValueError, TypeError):
            return [h.strip() for h in str(raw).split(',') if h.strip()]

    @classmethod
    def from_row(cls, row: Dict) -> 'Candidato':
        return cls(
            cedula=row.get('cedula', ''),
            nombre=row.get('nombre', ''),
            apellido=row.get('apellido', ''),
            email=row.get('email', ''),
            resumen=row.get('resumen', ''),
            habilidades=cls._parse_habilidades(row.get('habilidades')),
            experiencia_anos=row.get('experiencia_anos') or 0,
            direccion=row.get('direccion') or '',
            disponibilidad=row.get('disponibilidad') or '',
            salario_esperado=float(row.get('salario_esperado') or 0.0),
            fecha_registro=row.get('fecha_registro'),
            activo=bool(row['activo']) if row.get('activo') is not None else True,
        )

    def save(self) -> str:
        """Guarda o actualiza el candidato. La PK es natural (cedula), no requiere RETURNING."""
        habilidades_json = json.dumps(self.habilidades, ensure_ascii=False) if self.habilidades else '[]'

        with db.get_connection() as conn:
            cursor = conn.cursor()
            try:
                cursor.execute('SELECT cedula FROM candidatos WHERE cedula = %s', (self.cedula,))
                existing = cursor.fetchone()

                if existing:
                    cursor.execute(
                        '''
                        UPDATE candidatos
                           SET nombre = %s, apellido = %s, email = %s, resumen = %s,
                               habilidades = %s, experiencia_anos = %s, direccion = %s,
                               disponibilidad = %s, salario_esperado = %s, activo = %s
                         WHERE cedula = %s
                        ''',
                        (self.nombre, self.apellido, self.email, self.resumen,
                         habilidades_json, self.experiencia_anos, self.direccion,
                         self.disponibilidad, self.salario_esperado, self.activo,
                         self.cedula),
                    )
                else:
                    cursor.execute(
                        '''
                        INSERT INTO candidatos (cedula, nombre, apellido, email, resumen,
                                                habilidades, experiencia_anos, direccion,
                                                disponibilidad, salario_esperado, activo)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ''',
                        (self.cedula, self.nombre, self.apellido, self.email, self.resumen,
                         habilidades_json, self.experiencia_anos, self.direccion,
                         self.disponibilidad, self.salario_esperado, self.activo),
                    )
                return self.cedula
            except psycopg2.IntegrityError as exc:
                raise _integrity_error(exc) from exc

    @classmethod
    def get_by_cedula(cls, cedula: str) -> Optional['Candidato']:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM candidatos WHERE cedula = %s', (cedula,))
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    @classmethod
    def get_all(cls, activo: Optional[bool] = None) -> List['Candidato']:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            if activo is not None:
                cursor.execute('SELECT * FROM candidatos WHERE activo = %s ORDER BY fecha_registro DESC',
                               (bool(activo),))
            else:
                cursor.execute('SELECT * FROM candidatos ORDER BY fecha_registro DESC')
            return [cls.from_row(row) for row in cursor.fetchall()]

    @classmethod
    def get_paginated(cls, page: int = 1, per_page: int = 5, activo: Optional[bool] = None,
                      busqueda: str = '', disponibilidad: str = '') -> Dict[str, Any]:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            offset = (page - 1) * per_page

            conditions = []
            params = []

            if activo is not None:
                conditions.append('activo = %s')
                params.append(bool(activo))

            if busqueda:
                conditions.append(
                    '(nombre ILIKE %s OR apellido ILIKE %s OR email ILIKE %s OR habilidades ILIKE %s)'
                )
                search_term = f'%{busqueda}%'
                params.extend([search_term, search_term, search_term, search_term])

            if disponibilidad:
                conditions.append('disponibilidad = %s')
                params.append(disponibilidad)

            where_clause = 'WHERE ' + ' AND '.join(conditions) if conditions else ''

            cursor.execute(f'SELECT COUNT(*) AS total FROM candidatos {where_clause}', params)
            total = cursor.fetchone()['total']

            query = f'SELECT * FROM candidatos {where_clause} ORDER BY fecha_registro DESC LIMIT %s OFFSET %s'
            cursor.execute(query, params + [per_page, offset])

            candidatos = [cls.from_row(row) for row in cursor.fetchall()]

            total_pages = (total + per_page - 1) // per_page if total > 0 else 1
            has_prev = page > 1
            has_next = page < total_pages

            return {
                'candidatos': candidatos,
                'total': total,
                'page': page,
                'per_page': per_page,
                'total_pages': total_pages,
                'has_prev': has_prev,
                'has_next': has_next,
                'prev_num': page - 1 if has_prev else None,
                'next_num': page + 1 if has_next else None,
            }

    def delete(self) -> bool:
        if not self.cedula:
            return False
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM candidatos WHERE cedula = %s', (self.cedula,))
            return cursor.rowcount > 0


# SELECT único con JOIN a candidatos y cargos (evita N+1)
_POSTULACION_SELECT = '''
    SELECT p.id_postulacion, p.cedula, p.id_cargo, p.fecha_postulacion, p.estado,
           p.fuente_reclutamiento, p.notas, p.puntaje_evaluacion,
           p.fecha_actualizacion, p.activo,
           c.nombre AS cand_nombre, c.apellido AS cand_apellido, c.email AS cand_email,
           c.resumen AS cand_resumen, c.habilidades AS cand_habilidades,
           c.experiencia_anos AS cand_experiencia_anos, c.direccion AS cand_direccion,
           c.disponibilidad AS cand_disponibilidad,
           c.salario_esperado AS cand_salario_esperado,
           c.fecha_registro AS cand_fecha_registro, c.activo AS cand_activo,
           cg.nombre AS cargo_nombre, cg.departamento AS cargo_departamento,
           cg.estado AS cargo_estado, cg.id_sucursal AS cargo_id_sucursal
      FROM postulaciones p
      JOIN candidatos c ON c.cedula = p.cedula
      JOIN cargos cg ON cg.id_cargo = p.id_cargo
'''


@dataclass
class Postulacion:
    id_postulacion: Optional[int] = None
    cedula: str = ""
    id_cargo: int = 0
    fecha_postulacion: Optional[datetime] = None
    estado: str = "recibido"
    fuente_reclutamiento: str = ""
    notas: str = ""
    puntaje_evaluacion: Optional[int] = None
    fecha_actualizacion: Optional[datetime] = None
    activo: bool = True

    candidato: Optional[Candidato] = None
    cargo: Optional[Cargo] = None

    @classmethod
    def from_row(cls, row: Dict) -> 'Postulacion':
        return cls(
            id_postulacion=row.get('id_postulacion'),
            cedula=row.get('cedula', ''),
            id_cargo=row.get('id_cargo', 0),
            fecha_postulacion=row.get('fecha_postulacion'),
            estado=row.get('estado', 'recibido'),
            fuente_reclutamiento=row.get('fuente_reclutamiento') or '',
            notas=row.get('notas') or '',
            puntaje_evaluacion=row.get('puntaje_evaluacion'),
            fecha_actualizacion=row.get('fecha_actualizacion'),
            activo=bool(row['activo']) if row.get('activo') is not None else True,
        )

    @classmethod
    def _from_join(cls, row: Dict) -> 'Postulacion':
        """Construye la postulación con candidato y cargo desde una fila con JOIN."""
        postulacion = cls.from_row(row)

        if row.get('cand_nombre') is not None:
            postulacion.candidato = Candidato(
                cedula=row['cedula'],
                nombre=row.get('cand_nombre') or '',
                apellido=row.get('cand_apellido') or '',
                email=row.get('cand_email') or '',
                resumen=row.get('cand_resumen') or '',
                habilidades=Candidato._parse_habilidades(row.get('cand_habilidades')),
                experiencia_anos=row.get('cand_experiencia_anos') or 0,
                direccion=row.get('cand_direccion') or '',
                disponibilidad=row.get('cand_disponibilidad') or '',
                salario_esperado=float(row.get('cand_salario_esperado') or 0.0),
                fecha_registro=row.get('cand_fecha_registro'),
                activo=bool(row['cand_activo']) if row.get('cand_activo') is not None else True,
            )

        if row.get('cargo_nombre') is not None:
            postulacion.cargo = Cargo(
                id_cargo=row['id_cargo'],
                nombre=row.get('cargo_nombre') or '',
                departamento=row.get('cargo_departamento') or '',
                id_sucursal=row.get('cargo_id_sucursal'),
                estado=row.get('cargo_estado') or '',
            )

        return postulacion

    def save(self) -> int:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            try:
                if self.id_postulacion:
                    cursor.execute(
                        '''
                        UPDATE postulaciones
                           SET estado = %s,
                               fuente_reclutamiento = %s,
                               notas = %s,
                               puntaje_evaluacion = %s,
                               fecha_actualizacion = now(),
                               activo = %s
                         WHERE id_postulacion = %s
                        ''',
                        (self.estado, self.fuente_reclutamiento, self.notas,
                         self.puntaje_evaluacion, self.activo, self.id_postulacion),
                    )
                    return self.id_postulacion

                cursor.execute(
                    '''
                    INSERT INTO postulaciones (cedula, id_cargo, estado,
                                               fuente_reclutamiento, notas,
                                               puntaje_evaluacion, activo)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id_postulacion
                    ''',
                    (self.cedula, self.id_cargo, self.estado,
                     self.fuente_reclutamiento, self.notas,
                     self.puntaje_evaluacion, self.activo),
                )
                self.id_postulacion = cursor.fetchone()['id_postulacion']
                return self.id_postulacion
            except psycopg2.IntegrityError as exc:
                raise _integrity_error(exc) from exc

    def delete(self) -> bool:
        """Eliminar la postulación de la base de datos"""
        if not self.id_postulacion:
            return False
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('DELETE FROM postulaciones WHERE id_postulacion = %s',
                           (self.id_postulacion,))
            return cursor.rowcount > 0

    @classmethod
    def get_by_id(cls, id_postulacion: int) -> Optional['Postulacion']:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(_POSTULACION_SELECT + ' WHERE p.id_postulacion = %s',
                           (id_postulacion,))
            row = cursor.fetchone()
            return cls._from_join(row) if row else None

    @classmethod
    def get_por_candidato(cls, cedula: str) -> List['Postulacion']:
        """Todas las postulaciones de un candidato (1 query con JOIN)"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                _POSTULACION_SELECT + ' WHERE p.cedula = %s ORDER BY p.fecha_postulacion DESC',
                (cedula,),
            )
            return [cls._from_join(row) for row in cursor.fetchall()]

    @classmethod
    def get_all(cls, estado: Optional[str] = None, page: int = 1, per_page: int = 10) -> List['Postulacion']:
        """Postulaciones activas con paginación (1 query con JOIN)"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            query = _POSTULACION_SELECT + ' WHERE p.activo = TRUE'
            params = []
            if estado:
                query += ' AND p.estado = %s'
                params.append(estado)
            query += ' ORDER BY p.fecha_postulacion DESC LIMIT %s OFFSET %s'
            params.extend([per_page, (page - 1) * per_page])
            cursor.execute(query, params)
            return [cls._from_join(row) for row in cursor.fetchall()]

    @classmethod
    def get_total_count(cls, estado: Optional[str] = None) -> int:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            query = 'SELECT COUNT(*) AS total FROM postulaciones p WHERE p.activo = TRUE'
            params = []
            if estado:
                query += ' AND p.estado = %s'
                params.append(estado)
            cursor.execute(query, params)
            result = cursor.fetchone()
            return result['total'] if result else 0

    @classmethod
    def get_desactivadas(cls, page: int = 1, per_page: int = 10) -> List['Postulacion']:
        """Postulaciones desactivadas con paginación (1 query con JOIN)"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                _POSTULACION_SELECT
                + ' WHERE p.activo = FALSE ORDER BY p.fecha_postulacion DESC LIMIT %s OFFSET %s',
                (per_page, (page - 1) * per_page),
            )
            return [cls._from_join(row) for row in cursor.fetchall()]

    @classmethod
    def get_total_desactivadas(cls) -> int:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT COUNT(*) AS total FROM postulaciones WHERE activo = FALSE')
            result = cursor.fetchone()
            return result['total'] if result else 0

    @classmethod
    def get_por_cargo(cls, cargo_id: int) -> List['Postulacion']:
        """Postulaciones activas de un cargo (1 query con JOIN)"""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                _POSTULACION_SELECT
                + ' WHERE p.id_cargo = %s AND p.activo = TRUE ORDER BY p.fecha_postulacion DESC',
                (cargo_id,),
            )
            return [cls._from_join(row) for row in cursor.fetchall()]


@dataclass
class Referencia:
    id: Optional[int] = None
    cedula: str = ""
    nombre: str = ""
    empresa: str = ""
    cargo: str = ""
    telefono: str = ""
    email: str = ""
    relacion: str = "Amigo"
    descripcion: str = "No aplica"

    @classmethod
    def from_row(cls, row: Dict) -> 'Referencia':
        return cls(
            id=row.get('id'),
            cedula=row.get('cedula', ''),
            nombre=row.get('nombre', ''),
            empresa=row.get('empresa') or '',
            cargo=row.get('cargo') or '',
            telefono=row.get('telefono') or '',
            email=row.get('email') or '',
            relacion=row.get('relacion') or 'Amigo',
            descripcion=row.get('descripcion') or 'No aplica',
        )

    def save(self) -> int:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            if self.id:
                cursor.execute(
                    '''
                    UPDATE referencias_personales
                       SET nombre = %s, empresa = %s, cargo = %s, telefono = %s,
                           email = %s, relacion = %s, descripcion = %s
                     WHERE id = %s
                    ''',
                    (self.nombre, self.empresa, self.cargo, self.telefono,
                     self.email, self.relacion, self.descripcion, self.id),
                )
                return self.id

            cursor.execute(
                '''
                INSERT INTO referencias_personales
                    (cedula, nombre, empresa, cargo, telefono, email, relacion, descripcion)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                ''',
                (self.cedula, self.nombre, self.empresa, self.cargo,
                 self.telefono, self.email, self.relacion, self.descripcion),
            )
            self.id = cursor.fetchone()['id']
            return self.id


@dataclass
class Experiencia:
    id_experiencia: Optional[int] = None
    cedula: str = ""
    empresa: str = ""
    cargo: str = ""
    fecha_inicio: Optional[date] = None
    fecha_fin: Optional[date] = None
    actual: bool = False
    descripcion: str = ""

    @classmethod
    def from_row(cls, row: Dict) -> 'Experiencia':
        return cls(
            id_experiencia=row.get('id_experiencia'),
            cedula=row.get('cedula', ''),
            empresa=row.get('empresa', ''),
            cargo=row.get('cargo', ''),
            fecha_inicio=_to_date(row.get('fecha_inicio')),
            fecha_fin=_to_date(row.get('fecha_fin')),
            actual=bool(row['actual']) if row.get('actual') is not None else False,
            descripcion=row.get('descripcion') or '',
        )

    def save(self) -> int:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            if self.id_experiencia:
                cursor.execute(
                    '''
                    UPDATE experiencias
                       SET empresa = %s, cargo = %s, fecha_inicio = %s,
                           fecha_fin = %s, actual = %s, descripcion = %s
                     WHERE id_experiencia = %s
                    ''',
                    (self.empresa, self.cargo, self.fecha_inicio,
                     self.fecha_fin, self.actual, self.descripcion,
                     self.id_experiencia),
                )
                return self.id_experiencia

            cursor.execute(
                '''
                INSERT INTO experiencias
                    (cedula, empresa, cargo, fecha_inicio, fecha_fin, actual, descripcion)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id_experiencia
                ''',
                (self.cedula, self.empresa, self.cargo,
                 self.fecha_inicio, self.fecha_fin, self.actual, self.descripcion),
            )
            self.id_experiencia = cursor.fetchone()['id_experiencia']
            return self.id_experiencia


@dataclass
class EstadoPipeline:
    """Catálogo cat_estado_postulacion (fuente única de estados del pipeline)."""
    id_estado: int = 0
    codigo: str = ""
    descripcion: str = ""
    orden: Optional[int] = None

    @classmethod
    def from_row(cls, row: Dict) -> 'EstadoPipeline':
        return cls(
            id_estado=row.get('id_estado', 0),
            codigo=row.get('codigo', ''),
            descripcion=row.get('descripcion', ''),
            orden=row.get('orden'),
        )

    @classmethod
    def get_all(cls) -> List['EstadoPipeline']:
        """Todos los estados del pipeline, en el orden del catálogo."""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM cat_estado_postulacion ORDER BY orden NULLS LAST, id_estado')
            return [cls.from_row(row) for row in cursor.fetchall()]

    @classmethod
    def get_by_codigo(cls, codigo: str) -> Optional['EstadoPipeline']:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT * FROM cat_estado_postulacion WHERE codigo = %s', (codigo,))
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    @classmethod
    def get_siguientes_estados(cls, estado_actual: str) -> List[str]:
        """Transiciones válidas desde el estado actual (códigos en minúscula)."""
        return list(TRANSICIONES_ESTADO.get(estado_actual, ()))

    @classmethod
    def puede_transicionar(cls, estado_actual: str, nuevo_estado: str) -> bool:
        return nuevo_estado in cls.get_siguientes_estados(estado_actual)


@dataclass
class EstadisticasRRHH:
    """Clase para estadísticas de RRHH"""

    @classmethod
    def get_dashboard_stats(cls) -> Dict[str, Any]:
        """Obtener estadísticas para el dashboard"""
        try:
            with db.get_connection() as conn:
                cursor = conn.cursor()

                cursor.execute(
                    '''
                    SELECT
                        (SELECT COUNT(*) FROM cargos WHERE estado = %s) AS cargos_activos,
                        (SELECT COUNT(*) FROM candidatos) AS total_candidatos,
                        (SELECT COUNT(*) FROM candidatos WHERE activo = TRUE) AS candidatos_activos,
                        (SELECT COUNT(*) FROM postulaciones) AS total_postulaciones,
                        (SELECT COUNT(*) FROM cargos) AS total_cargos
                    ''',
                    ('Activo',),
                )
                row = cursor.fetchone()

                cursor.execute(
                    'SELECT estado, COUNT(*) AS total FROM postulaciones GROUP BY estado'
                )
                por_estado = {r['estado']: r['total'] for r in cursor.fetchall()}

                pendientes = por_estado.get('recibido', 0) + por_estado.get('en_revision', 0)

                return {
                    'cargos_activos': row['cargos_activos'],
                    'total_candidatos': row['total_candidatos'],
                    'candidatos_activos': row['candidatos_activos'],
                    'total_postulaciones': row['total_postulaciones'],
                    'postulaciones_pendientes': pendientes,
                    'total_cargos': row['total_cargos'],
                    'por_estado': por_estado,
                }
        except Exception:
            logger.exception('Error calculando estadísticas del dashboard')
            return {
                'cargos_activos': 0,
                'total_candidatos': 0,
                'candidatos_activos': 0,
                'total_postulaciones': 0,
                'postulaciones_pendientes': 0,
                'total_cargos': 0,
                'por_estado': {},
            }


@dataclass
class PasswordReset:
    """Token de recuperación de contraseña (se guarda el hash, nunca el token)."""
    id_reset: Optional[int] = None
    id_usuario: Optional[int] = None
    token_hash: str = ""
    ip_solicitud: Optional[str] = None
    expira_en: Optional[datetime] = None
    usado_en: Optional[datetime] = None
    created_at: Optional[datetime] = None

    @classmethod
    def from_row(cls, row: Dict) -> 'PasswordReset':
        return cls(
            id_reset=row.get('id_reset'),
            id_usuario=row.get('id_usuario'),
            token_hash=(row.get('token_hash') or '').strip(),
            ip_solicitud=row.get('ip_solicitud'),
            expira_en=row.get('expira_en'),
            usado_en=row.get('usado_en'),
            created_at=row.get('created_at'),
        )

    @classmethod
    def crear(cls, id_usuario: int, token_hash: str, ip: Optional[str],
              minutos: int) -> int:
        """Invalida los tokens previos del usuario y crea uno nuevo."""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                UPDATE password_resets
                   SET usado_en = now()
                 WHERE id_usuario = %s AND usado_en IS NULL
                ''',
                (id_usuario,),
            )
            cursor.execute(
                '''
                INSERT INTO password_resets (id_usuario, token_hash, ip_solicitud, expira_en)
                VALUES (%s, %s, %s, now() + make_interval(mins => %s))
                RETURNING id_reset
                ''',
                (id_usuario, token_hash, ip, minutos),
            )
            return cursor.fetchone()['id_reset']

    @classmethod
    def vigente(cls, token_hash: str) -> Optional['PasswordReset']:
        """Token sin usar y sin caducar, o None."""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT *
                  FROM password_resets
                 WHERE token_hash = %s
                   AND usado_en IS NULL
                   AND expira_en > now()
                 LIMIT 1
                ''',
                (token_hash,),
            )
            row = cursor.fetchone()
            return cls.from_row(row) if row else None

    @classmethod
    def marcar_usado(cls, id_reset: int) -> None:
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'UPDATE password_resets SET usado_en = now() WHERE id_reset = %s',
                (id_reset,),
            )

    @classmethod
    def segundos_desde_ultimo(cls, id_usuario: int) -> Optional[int]:
        """Segundos desde la última solicitud del usuario (None si es la primera)."""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT EXTRACT(EPOCH FROM (now() - MAX(created_at)))::int AS segundos
                  FROM password_resets
                 WHERE id_usuario = %s
                ''',
                (id_usuario,),
            )
            row = cursor.fetchone()
            return row['segundos'] if row and row['segundos'] is not None else None

    @classmethod
    def solicitudes_por_ip(cls, ip: str, minutos: int) -> int:
        """Solicitudes hechas desde una IP en los últimos N minutos."""
        with db.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                '''
                SELECT count(*) AS total
                  FROM password_resets
                 WHERE ip_solicitud = %s
                   AND created_at > now() - make_interval(mins => %s)
                ''',
                (ip, minutos),
            )
            return cursor.fetchone()['total']
