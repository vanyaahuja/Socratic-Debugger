import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.schema import CreateTable
from sqlalchemy.dialects import postgresql
from database.config import database_url, engine_options
from database.db import Base
from database.transfer_to_postgres import copy_history, read_source
from models import User, AccountSession


def test_postgres_configuration_and_secret_safe_validation():
    url = database_url('postgresql://user:secret@db.example.test/app?sslmode=require', production=True)
    assert url.drivername == 'postgresql+psycopg'
    options = engine_options(url)
    assert options['pool_pre_ping'] and 'check_same_thread' not in options['connect_args']
    assert database_url('postgres://u:p@host/db').drivername == 'postgresql+psycopg'
    for value in (None, 'sqlite:///file.db', 'postgresql://u:secret@host/db'):
        with pytest.raises(RuntimeError) as error:
            database_url(value, production=True)
        assert 'secret' not in str(error.value)


def test_all_models_compile_for_postgres():
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert 'DATETIME' not in ddl


def test_copy_is_readonly_dry_run_preserves_identity_and_refuses_nonempty(tmp_path):
    path = tmp_path / 'original.db'
    original = create_engine('sqlite:///' + str(path))
    Base.metadata.create_all(original)
    from datetime import datetime, timedelta
    with original.begin() as conn:
        conn.execute(User.__table__.insert(), {'id': 7, 'name': 'Learner', 'auth_identity': 'verified-provider-hash', 'email': 'a@example.test'})
        conn.execute(AccountSession.__table__.insert(), {'user_id': 7, 'token_hash': 'private-session-hash', 'expires_at': datetime.utcnow() + timedelta(days=1)})
    original.dispose()
    before = path.read_bytes()
    source = read_source(path)
    target = create_engine('sqlite:///' + str(tmp_path / 'target.db'))
    assert copy_history(source, target)['users'] == 1
    assert inspect(target).get_table_names() == []  # dry run creates no tables
    copy_history(source, target, apply=True)
    with target.connect() as conn:
        assert conn.execute(select(User.auth_identity)).scalar_one() == 'verified-provider-hash'
        assert conn.execute(select(AccountSession.token_hash)).first() is None
    with pytest.raises(ValueError, match='already contains'):
        copy_history(source, target, apply=True)
    assert path.read_bytes() == before
    with source.connect() as conn:
        with pytest.raises(Exception): conn.exec_driver_sql('DELETE FROM users')
    source.dispose(); target.dispose()
