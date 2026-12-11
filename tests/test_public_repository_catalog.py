from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects import postgresql

from backend.config import get_settings
from backend.core.repo_access import ReadOnlyRepositorySession, readable_repository_condition
from backend.db.models import Repository


def test_public_ids_default_empty_and_only_uuid_config():
    settings = get_settings()
    assert type(settings).model_fields['public_repository_ids'].default == ()
    with pytest.raises(ValidationError):
        type(settings)(**{**settings.model_dump(), 'public_repository_ids':['not-a-uuid']})


def test_read_condition_uses_active_identity_and_current_publication():
    user, repo = uuid4(), uuid4()
    settings = SimpleNamespace(public_repository_ids=(repo,))
    def sql():
        return str(select(Repository.id).where(readable_repository_condition(user, settings)).compile(
            dialect=postgresql.dialect(), compile_kwargs={'literal_binds':True}))
    published=sql()
    assert str(user) in published and str(repo) in published
    assert 'repositories.owner_id =' in published and 'users.is_active IS true' in published
    settings.public_repository_ids=()
    assert str(repo) not in sql() and str(user) in sql()


def test_read_only_session_exposes_neither_status_writes_nor_connection():
    session=ReadOnlyRepositorySession(record=SimpleNamespace(id=uuid4()))
    assert session.record.id
    with pytest.raises(AttributeError):session.set_status('ready')
    with pytest.raises(AttributeError):_ = session.connection


def test_public_view_never_exports_owner_or_host_path():
    from backend.api.v1.repositories import public_repository
    row=SimpleNamespace(id=uuid4(),alias='published',owner_id=uuid4(),root_path='private host path',
        source_url=None,source_metadata={'fetched_commit':'a'*40},index_status='not_indexed',indexed_commit=None)
    value=public_repository(row)
    assert value['read_only'] is True and value['fixed_commit']=='a'*40
    assert 'root_path' not in value and 'owner_id' not in value and 'source_metadata' not in value
