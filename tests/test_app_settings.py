from pathlib import Path

import app_settings


def test_save_secret_updates_only_named_value(monkeypatch, tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("OTHER_SECRET=keep\nCOINALYZE_API_KEY=old\n", encoding="utf-8")
    monkeypatch.setattr(app_settings, "ENV_FILE", env)
    app_settings.save_secret("COINALYZE_API_KEY", "new-key")
    content = env.read_text(encoding="utf-8")
    assert "COINALYZE_API_KEY=new-key" in content
    assert "OTHER_SECRET=keep" in content
