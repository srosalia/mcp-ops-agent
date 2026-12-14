from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.main import AppContainer, create_app
from app.config import Settings


@pytest.fixture()
def isolated_container(tmp_path: Path) -> AppContainer:
    db_file = tmp_path / "test_ops.db"
    settings = Settings(
        llm_provider="mock",
        anthropic_api_key="",
        openai_api_key="",
        auto_fallback_to_mock=True,
        database_url=f"sqlite:///{db_file}",
        govph_live_fetch=False,
        approval_secret="test-secret-key-for-hmac-verification",
        llm_retry_base_delay=0.01,
    )
    return AppContainer(settings=settings)


@pytest.fixture()
def api_client(isolated_container: AppContainer) -> TestClient:
    app = create_app(isolated_container)
    return TestClient(app)
