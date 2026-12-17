"""Database URL handling kept separate so it can be checked without connecting."""
from sqlalchemy.engine import make_url


def database_url(raw, *, production=False):
    if production and not raw:
        raise RuntimeError('DATABASE_URL is required in production.')
    url = make_url(raw or 'sqlite:///./socratic_debugger.db')
    if url.drivername in ('postgres', 'postgresql'):
        url = url.set(drivername='postgresql+psycopg')
    if url.drivername not in ('sqlite', 'sqlite+pysqlite', 'postgresql+psycopg'):
        raise RuntimeError('Use SQLite locally or PostgreSQL with the psycopg driver.')
    if production:
        if url.get_backend_name() != 'postgresql':
            raise RuntimeError('Production requires PostgreSQL; local SQLite storage is not persistent on Render Free.')
        if url.query.get('sslmode') not in ('require', 'verify-ca', 'verify-full'):
            raise RuntimeError('Production DATABASE_URL must require TLS (sslmode=require or stronger).')
    return url


def engine_options(url):
    if url.get_backend_name() == 'sqlite':
        return {'connect_args': {'check_same_thread': False}}
    # Recheck pooled connections after the managed database wakes from idle.
    return {'pool_pre_ping': True, 'pool_size': 5, 'max_overflow': 0,
            'connect_args': {'connect_timeout': 15}}
