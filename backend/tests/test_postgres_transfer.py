"""Run only against an explicitly supplied test Postgres; isolate a fresh schema."""
import os
import uuid
import pytest
from sqlalchemy import create_engine, select, text
from database.config import database_url, engine_options
from database.db import Base
from database.transfer_to_postgres import copy_history, read_source
from models import User, Problem, Session, RevisionJournal


@pytest.mark.skipif(not os.getenv('TEST_DATABASE_URL'), reason='Set TEST_DATABASE_URL for the PostgreSQL integration check.')
def test_actual_postgres_transfer_preserves_json_dates_notes_and_sequences(tmp_path):
    url = database_url(os.environ['TEST_DATABASE_URL'])
    admin = create_engine(url, **engine_options(url))
    schema = 'transfer_test_' + uuid.uuid4().hex
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA {schema}'))
    target = create_engine(url, **{**engine_options(url), 'connect_args': {'options': '-csearch_path=' + schema}})
    source = None
    try:
        original = create_engine('sqlite:///' + str(tmp_path / 'original.db'))
        Base.metadata.create_all(original)
        from datetime import datetime
        with original.begin() as conn:
            conn.execute(User.__table__.insert(), {'id': 7, 'name': 'Learner', 'auth_identity': 'provider-subject-hash'})
            conn.execute(Problem.__table__.insert(), dict(id=9, title='Test', description='', difficulty='easy',
                concept='loop', bug_category='boundary', language='python', starter_code='', reference_solution='',
                tests={'visible': [{'stdin': '1'}], 'hidden': []}, source='leetcode', external_slug='test'))
            conn.execute(Session.__table__.insert(), dict(id=3, user_id=7, problem_id=9, state='ANALYZING'))
            conn.execute(RevisionJournal.__table__.insert(), dict(id=4, user_id=7, problem_id=9,
                how_found='The last element was skipped.', how_fixed='I included the final candidate.',
                takeaway='Trace one element.', reviewed=True, generation_token='old-lease', generation_started_at=datetime.utcnow()))
        original.dispose()
        before = (tmp_path / 'original.db').read_bytes()
        source = read_source(tmp_path / 'original.db')
        assert copy_history(source, target)['revision_journal'] == 1
        copy_history(source, target, apply=True)
        with target.begin() as conn:
            assert conn.scalar(select(Problem.tests))['visible'][0]['stdin'] == '1'
            assert conn.scalar(select(Session.state)) == 'READY'
            note = conn.execute(select(RevisionJournal.__table__)).mappings().one()
            assert note['reviewed'] is True and note['generation_token'] is None
            new_id = conn.execute(User.__table__.insert().values(name='Next').returning(User.id)).scalar_one()
            assert new_id > 7
        assert before == (tmp_path / 'original.db').read_bytes()
        with pytest.raises(ValueError, match='already contains'):
            copy_history(source, target, apply=True)
    finally:
        if source is not None: source.dispose()
        target.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA {schema} CASCADE'))
        admin.dispose()
