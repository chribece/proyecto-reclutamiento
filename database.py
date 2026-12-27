import atexit
import threading
from contextlib import contextmanager

import psycopg2
import psycopg2.extras
from psycopg2 import pool

from config import Config


class DatabaseManager:
    """
    Gestor de conexiones PostgreSQL basado en ThreadedConnectionPool.

    El pool se crea de forma perezosa en el primer uso para que el proceso
    pueda arrancar aunque la base de datos esté temporalmente caída.
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._pool = None
        self._lock = threading.Lock()
        self._initialized = True

    @property
    def pool(self):
        return self._get_pool()

    def _get_pool(self):
        """Crea el pool en el primer acceso (thread-safe)."""
        if self._pool is None:
            with self._lock:
                if self._pool is None:
                    self._pool = pool.ThreadedConnectionPool(
                        Config.DB_POOL_MIN,
                        Config.DB_POOL_MAX,
                        dsn=Config.DATABASE_URL,
                        connect_timeout=Config.DB_CONNECT_TIMEOUT,
                        cursor_factory=psycopg2.extras.RealDictCursor,
                    )
                    atexit.register(self.close_pool)
        return self._pool

    def _acquire(self):
        """Obtiene una conexión viva del pool, reemplazándola si está cerrada."""
        connection_pool = self._get_pool()
        conn = connection_pool.getconn()
        if conn.closed != 0:
            connection_pool.putconn(conn, close=True)
            conn = connection_pool.getconn()
        return conn

    @contextmanager
    def get_connection(self):
        """
        Context manager de conexión:
          * commit() si el bloque termina sin excepción
          * rollback() si se lanza una excepción (que se propaga)
          * la conexión se devuelve SIEMPRE al pool
        """
        conn = self._acquire()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            if conn.closed:
                self._get_pool().putconn(conn, close=True)
            else:
                self._get_pool().putconn(conn)

    def close_pool(self):
        """Cierra todas las conexiones del pool (registrado en atexit)."""
        if self._pool is not None and not self._pool.closed:
            self._pool.closeall()
            self._pool = None


# Singleton
db = DatabaseManager()
