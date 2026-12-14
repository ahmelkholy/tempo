import json
import importlib
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from src.core import MAX_SYNC_RETRIES, TaskManager
from src.google_integration import GoogleIntegration, SCOPES


class StubGoogleIntegration:
    def __init__(self, remote_tasks=None):
        self.remote_tasks = remote_tasks or []
        self.created = []
        self.updated = []
        self.deleted = []

    def is_enabled(self):
        return True

    def fetch_remote_tasks(
        self, task_list_id, include_completed=True, updated_min=None
    ):
        return list(self.remote_tasks)

    def create_task(self, task_list_id, title, notes="", due=None, *, completed=False):
        google_id = f"created-{len(self.created) + 1}"
        self.created.append(
            {
                "task_list_id": task_list_id,
                "title": title,
                "notes": notes,
                "due": due,
                "completed": completed,
                "id": google_id,
            }
        )
        return {"id": google_id}

    def update_task(
        self, task_list_id, task_id, title=None, notes=None, completed=None
    ):
        self.updated.append(
            {
                "task_list_id": task_list_id,
                "task_id": task_id,
                "title": title,
                "notes": notes,
                "completed": completed,
            }
        )
        return {"id": task_id}

    def delete_task(self, task_list_id, task_id):
        self.deleted.append({"task_list_id": task_list_id, "task_id": task_id})
        return True


def write_tasks(path: Path, payload):
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def test_install_credentials_content_saves_valid_json(tmp_path):
    integration = GoogleIntegration(tmp_path)

    saved_path = integration.install_credentials_content(
        json.dumps(
            {
                "installed": {
                    "client_id": "client-id",
                    "project_id": "project-id",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "client_secret": "client-secret",
                    "redirect_uris": ["http://localhost"],
                }
            }
        )
    )

    saved_payload = json.loads(saved_path.read_text(encoding="utf-8"))
    assert saved_path == tmp_path / "google_credentials.json"
    assert saved_payload["installed"]["client_id"] == "client-id"


def test_load_tasks_carries_forward_incomplete_tasks(tmp_path):
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    today = datetime.now().strftime("%Y-%m-%d")
    write_tasks(
        tmp_path / "daily_tasks.json",
        {
            yesterday: [
                {
                    "id": f"{yesterday}_carry",
                    "title": "Carry me forward",
                    "description": "",
                    "completed": False,
                    "pomodoros_planned": 1,
                    "pomodoros_completed": 0,
                    "created_at": f"{yesterday}T10:00:00",
                    "completed_at": None,
                },
                {
                    "id": f"{yesterday}_done",
                    "title": "Keep me in history",
                    "description": "",
                    "completed": True,
                    "pomodoros_planned": 1,
                    "pomodoros_completed": 1,
                    "created_at": f"{yesterday}T09:00:00",
                    "completed_at": f"{yesterday}T11:00:00",
                },
            ],
            today: [],
        },
    )

    manager = TaskManager(data_dir=tmp_path)

    today_task_ids = [task.id for task in manager.get_today_tasks()]
    assert f"{yesterday}_carry" in today_task_ids
    assert f"{yesterday}_done" not in today_task_ids
    assert [task.id for task in manager.tasks[yesterday]] == [f"{yesterday}_done"]


def test_sync_with_cloud_pulls_remote_incomplete_tasks_into_current_tasks(tmp_path):
    remote_updated = (datetime.now() - timedelta(days=3)).isoformat()
    integration = StubGoogleIntegration(
        remote_tasks=[
            {
                "id": "remote-1",
                "title": "Remote task",
                "notes": "from google",
                "status": "needsAction",
                "updated": remote_updated,
            }
        ]
    )
    manager = TaskManager(
        data_dir=tmp_path,
        google_integration=integration,
        google_task_list_id="@default",
    )

    summary = manager.sync_with_cloud()

    assert summary["pulled"] == 1
    assert any(task.google_id == "remote-1" for task in manager.get_today_tasks())


def test_sync_with_cloud_updates_local_task_from_newer_remote_changes(tmp_path):
    today = datetime.now().strftime("%Y-%m-%d")
    write_tasks(
        tmp_path / "daily_tasks.json",
        {
            today: [
                {
                    "id": f"{today}_local",
                    "title": "Local title",
                    "google_id": "remote-2",
                    "description": "local",
                    "completed": False,
                    "pomodoros_planned": 1,
                    "pomodoros_completed": 0,
                    "created_at": f"{today}T08:00:00",
                    "updated_at": f"{today}T08:00:00",
                    "completed_at": None,
                }
            ]
        },
    )
    integration = StubGoogleIntegration(
        remote_tasks=[
            {
                "id": "remote-2",
                "title": "Remote title",
                "notes": "remote notes",
                "status": "completed",
                "updated": f"{today}T10:00:00",
                "completed": f"{today}T10:00:00",
            }
        ]
    )
    manager = TaskManager(
        data_dir=tmp_path,
        google_integration=integration,
        google_task_list_id="@default",
    )

    summary = manager.sync_with_cloud()
    task = manager.get_task_by_id(f"{today}_local")

    assert summary["updated"] == 1
    assert task is not None
    assert task.title == "Remote title"
    assert task.description == "remote notes"
    assert task.completed is True


def test_ui_module_has_google_browser_setup_dependencies():
    for module_name in (
        "src.ui",
        "matplotlib.pyplot",
        "matplotlib.backends.backend_tkagg",
        "pandas",
        "seaborn",
    ):
        sys.modules.pop(module_name, None)

    ui = importlib.import_module("src.ui")

    assert hasattr(ui, "webbrowser")
    assert ui.GOOGLE_OAUTH_SETUP_URL.startswith("https://")
    assert "matplotlib.pyplot" not in sys.modules
    assert "pandas" not in sys.modules
    assert "seaborn" not in sys.modules


def test_sync_with_cloud_pushes_newer_local_completion_to_google(tmp_path):
    today = datetime.now().strftime("%Y-%m-%d")
    write_tasks(
        tmp_path / "daily_tasks.json",
        {
            today: [
                {
                    "id": f"{today}_local_complete",
                    "title": "Finish spec",
                    "google_id": "remote-3",
                    "description": "done locally",
                    "completed": True,
                    "pomodoros_planned": 1,
                    "pomodoros_completed": 1,
                    "created_at": f"{today}T08:00:00",
                    "updated_at": f"{today}T10:00:00",
                    "completed_at": f"{today}T10:00:00",
                }
            ]
        },
    )
    integration = StubGoogleIntegration(
        remote_tasks=[
            {
                "id": "remote-3",
                "title": "Finish spec",
                "notes": "not done yet",
                "status": "needsAction",
                "updated": f"{today}T08:30:00",
            }
        ]
    )
    manager = TaskManager(
        data_dir=tmp_path,
        google_integration=integration,
        google_task_list_id="@default",
    )

    summary = manager.sync_with_cloud()

    assert summary["updated"] == 1
    assert integration.updated
    assert integration.updated[-1]["task_id"] == "remote-3"
    assert integration.updated[-1]["completed"] is True


def test_google_integration_requests_tasks_scope_only():
    assert SCOPES == ["https://www.googleapis.com/auth/tasks"]


def test_google_integration_status_includes_last_error(tmp_path):
    integration = GoogleIntegration(tmp_path)

    integration._set_last_error("Tasks API disabled", "https://console.example.com")
    status = integration.get_connection_status()

    assert status["last_error"] == "Tasks API disabled"
    assert status["last_error_help_url"] == "https://console.example.com"


def test_sync_queue_respects_backoff_during_cloud_sync(tmp_path):
    integration = StubGoogleIntegration()
    manager = TaskManager(data_dir=tmp_path)
    manager.google_integration = integration
    manager.google_task_list_id = "@default"
    manager._sync_queue = [
        {
            "action": "delete",
            "task_id": "local-1",
            "google_id": "remote-1",
            "payload": {},
            "retries": 1,
            "next_attempt": time.time() + 3600,
        }
    ]
    manager._save_sync_queue()

    summary = manager.sync_with_cloud()

    assert summary["queued"] == 1
    assert integration.deleted == []
    assert len(manager._sync_queue) == 1


def test_sync_queue_exhaustion_moves_entry_to_dead_queue(tmp_path):
    integration = StubGoogleIntegration()

    def fail_delete(task_list_id, task_id):
        integration.deleted.append({"task_list_id": task_list_id, "task_id": task_id})
        return False

    integration.delete_task = fail_delete
    manager = TaskManager(data_dir=tmp_path)
    manager.google_integration = integration
    manager.google_task_list_id = "@default"
    manager._sync_queue = [
        {
            "action": "delete",
            "task_id": "local-2",
            "google_id": "remote-2",
            "payload": {},
            "retries": MAX_SYNC_RETRIES - 1,
            "next_attempt": 0,
        }
    ]
    manager._save_sync_queue()

    manager._process_sync_queue(force=True)

    dead_entries = json.loads((tmp_path / "sync_queue.dead.json").read_text())
    assert manager._sync_queue == []
    assert dead_entries[0]["task_id"] == "local-2"
    assert dead_entries[0]["dead_reason"] == "max_retries_exceeded"
    assert manager._sync_states["local-2"] == "error"


def test_delete_sync_removes_older_pending_actions_for_same_task(tmp_path):
    manager = TaskManager(data_dir=tmp_path)
    task = manager.add_task("Draft paper")
    task.google_id = "remote-3"
    manager._sync_queue = [
        {"action": "create", "task_id": task.id, "payload": task.to_dict()},
        {"action": "update", "task_id": task.id, "payload": task.to_dict()},
    ]

    manager._enqueue_sync("delete", task)

    assert [entry["action"] for entry in manager._sync_queue] == ["delete"]
    assert manager._sync_queue[0]["google_id"] == "remote-3"


def test_packaged_gui_entrypoint_is_importable():
    focus_app = importlib.import_module("focus_app")

    assert callable(focus_app.main)


def test_task_list_display_prefers_title_and_handles_duplicates():
    from src.ui import SettingsDialog

    options = {"Primary task list": "@default"}

    first = SettingsDialog._task_list_display("Work", "list-1", options)
    options[first] = "list-1"
    second = SettingsDialog._task_list_display("Work", "list-2", options)

    assert first == "Work"
    assert second == "Work (list-2)"


def test_hidden_google_completion_is_applied_with_real_utc_timestamp(tmp_path):
    from datetime import timezone

    manager = TaskManager(data_dir=tmp_path)
    task = manager.add_task("Finish notes")
    task.google_id = "existing"
    task.updated_at = (datetime.now() - timedelta(hours=2)).isoformat()
    stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    remote = {
        "id": "existing",
        "title": task.title,
        "hidden": True,
        "status": "completed",
        "updated": stamp,
    }
    manager.google_integration = StubGoogleIntegration(
        [remote, {**remote, "id": "archived"}]
    )
    assert manager.sync_with_cloud()["updated"] == 1
    assert task.completed and len(manager.get_all_tasks()) == 1
    assert manager._google_checkpoint == stamp
    assert manager.sync_with_cloud()["updated"] == 0
    assert not manager.google_integration.updated


def test_delete_survives_network_failure_and_restart(tmp_path, monkeypatch):
    manager = TaskManager(data_dir=tmp_path)
    task = manager.add_task("Remove once")
    task.google_id = "remote"
    manager.google_integration = StubGoogleIntegration()
    monkeypatch.setattr(manager, "_process_sync_queue_async", lambda: None)

    def offline(*args):
        raise OSError("temporary network error")

    manager.google_integration.delete_task = offline
    manager.delete_task(task.id)
    manager._process_sync_queue()
    assert manager._sync_queue[0]["retries"] == 1

    restored = TaskManager(data_dir=tmp_path)
    account = StubGoogleIntegration(
        [{"id": "remote", "title": task.title, "status": "needsAction"}]
    )
    restored.google_integration = account
    assert restored.sync_with_cloud()["queued"] == 1
    assert not restored.get_all_tasks()
    restored._process_sync_queue(force=True)
    assert not restored._sync_queue
    assert account.deleted == [{"task_list_id": "@default", "task_id": "remote"}]


def test_deleting_during_insert_keeps_the_returned_google_id(tmp_path):
    import threading

    manager = TaskManager(data_dir=tmp_path)
    account = StubGoogleIntegration()
    started, release = threading.Event(), threading.Event()
    insert = account.create_task

    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(4)
        return insert(*args, **kwargs)

    account.create_task = delayed
    manager.google_integration = account
    task = manager.add_task("Short-lived")
    try:
        assert started.wait(2)
        worker = manager._queue_worker
        manager.update_task_title(task.id, "Edited while sending")
        manager.delete_task(task.id)
    finally:
        release.set()
    worker.join(4)
    assert not worker.is_alive()
    assert len(account.created) == 1
    assert account.deleted == [{"task_list_id": "@default", "task_id": "created-1"}]
    assert not manager._sync_queue and not manager.get_all_tasks()


def test_google_fetch_reads_every_page_and_passes_change_filter(tmp_path):
    from unittest.mock import Mock

    integration = GoogleIntegration(tmp_path)
    integration.is_enabled = lambda: True
    resource = Mock()
    integration.tasks_service = Mock()
    integration.tasks_service.tasks.return_value = resource
    first, second = Mock(), Mock()
    resource.list.return_value = first
    first.execute.return_value = {"items": [{"id": "first"}], "nextPageToken": "next"}
    second.execute.return_value = {"items": [{"id": "second", "deleted": True}]}
    resource.list_next.side_effect = [second, None]
    stamp = "2026-11-27T12:00:00.000Z"
    assert [
        r["id"] for r in integration.fetch_remote_tasks("list", updated_min=stamp)
    ] == ["first", "second"]
    args = resource.list.call_args.kwargs
    assert args["updatedMin"] == stamp and args["showHidden"] and args["showDeleted"]


def test_remote_tombstone_does_not_delete_unrelated_local_tasks(tmp_path):
    manager = TaskManager(data_dir=tmp_path)
    removed = manager.add_task("Removed on phone")
    removed.google_id = "removed"
    keep = manager.add_task("Still here")
    keep.google_id = "keep"
    manager.google_integration = StubGoogleIntegration(
        [{"id": "removed", "deleted": True}]
    )
    assert manager.sync_with_cloud()["updated"] == 1
    assert [t.id for t in manager.get_all_tasks()] == [keep.id]


def test_linked_tasks_keep_their_google_list_after_switch_and_restart(tmp_path):
    account = StubGoogleIntegration([{"id": "linked", "title": "Work task"}])
    manager = TaskManager(tmp_path, account, "work")
    manager.sync_with_cloud()
    manager = TaskManager(tmp_path, account, "personal")
    task = manager.get_all_tasks()[0]
    manager.complete_task(task.id)
    manager._process_sync_queue()
    assert account.updated[-1]["task_list_id"] == "work"
    assert account.updated[-1]["completed"]


def test_local_only_task_does_not_create_a_sync_queue(tmp_path):
    integration = GoogleIntegration(tmp_path)
    manager = TaskManager(tmp_path, integration)
    task = manager.add_task("Local task")
    manager.complete_task(task.id)
    assert not manager._sync_queue_file.exists()
