from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.models import Dataset, DatasetVersion, Project, StoredFile, utcnow


@pytest.fixture
def client(db_session):
    with TestClient(create_app(start_dispatcher=False)) as value:
        yield value


def test_project_and_dataset_directories_keep_total_and_stable_owned_pages(client, db_session):
    owner = get_settings().dev_owner_id
    timestamp = utcnow()
    projects = [Project(owner_id=owner, name=f"project {i}", created_at=timestamp) for i in range(3)]
    datasets = [Dataset(owner_id=owner, name=f"dataset {i}", source_sha256=uuid4().hex * 2,
                        created_at=timestamp) for i in range(3)]
    source = StoredFile(owner_id=owner, kind="upload", key="upload/test.xlsx", original_name="test.xlsx",
                        media_type="application/octet-stream", sha256="a" * 64, size=0)
    db_session.add_all([*projects, *datasets, source, Project(owner_id="other", name="foreign"),
                        Dataset(owner_id="other", name="foreign", source_sha256="b" * 64)])
    db_session.flush()
    versions = [DatasetVersion(dataset_id=dataset.id, source_file_id=source.id, status="ready") for dataset in datasets]
    db_session.add_all(versions)
    db_session.flush()
    for path, rows in (("/api/projects", projects), ("/api/datasets", datasets)):
        expected = sorted([row.id for row in rows], reverse=True)
        items = []
        cursor = None
        for index in range(3):
            query = {"limit": 1, **({"cursor": cursor} if cursor else {})}
            response = client.get(path, params=query)
            assert response.status_code == 200, response.text
            page = response.json()
            assert page["total"] == 3 and page["returned_count"] == 1
            items.extend(page["items"])
            cursor = page["next_cursor"]
            assert bool(cursor) is (index < 2)
        assert [item["id"] for item in items] == expected
        assert client.get(path, params={"cursor": "invalid"}).status_code == 422
        if path.endswith("datasets"):
            assert {item["versions"][0]["id"] for item in items} == {version.id for version in versions}
        else:
            assert all(item["current_report_version_id"] is None for item in items)
