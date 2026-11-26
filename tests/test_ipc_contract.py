"""Documented JSON-RPC contract for VNPMClient and IPCServer."""

import time
from unittest.mock import MagicMock

from vnpatchmanager.ipc_service import IPCServer, VNPMClient

STATUS_KEYS = ("status", "app_name", "version", "mode", "local_path", "steam_root")
JOB_KEYS = ("job_id", "method", "status", "result", "error", "logs")
TICKET_KEYS = ("job_id", "method", "status")


def _start(tmp_path, service, name="contract.sock"):
    sock_path = tmp_path / name
    server = IPCServer(service=service, socket_path=sock_path)
    server.start(background=True)
    deadline = time.monotonic() + 2
    while not sock_path.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    return server, VNPMClient(socket_path=sock_path)


def test_ipc_contract_methods_and_job_tickets(tmp_path):
    """Socket callers get a job ticket and the documented record shape."""
    service = MagicMock()
    service.get_status.return_value = {
        "status": "running",
        "app_name": "VN Patch Manager",
        "version": "0.2.0",
        "mode": "local",
        "local_path": "/home/deck/patches",
        "steam_root": "/home/deck/.local/share/Steam",
    }
    service.scan_games.return_value = {"900001": {"name": "Example Visual Novel"}}
    service.apply_patch.return_value = {"success": True, "message": "applied"}
    service.restore_backup.return_value = {"success": True}
    service.restore_via_steam.return_value = {"success": True}
    service.fix_codecs.return_value = {"success": True}

    server, client = _start(tmp_path, service)
    try:
        status = client.get_status()
        for key in STATUS_KEYS:
            assert key in status
        assert status["status"] == "running"
        assert status["local_path"] == "/home/deck/patches"

        ticket = client.scan_games()
        assert set(ticket) == set(TICKET_KEYS)
        assert ticket["method"] == "scan_games"
        assert ticket["status"] == "queued"
        scan = client.wait_job(ticket["job_id"], timeout=3)
        for key in JOB_KEYS:
            assert key in scan
        assert scan["status"] == "succeeded"
        assert scan["result"]["900001"]["name"] == "Example Visual Novel"

        for method, call in (
            ("apply_patch", lambda: client.apply_patch("900001")),
            ("restore_backup", lambda: client.restore_backup("900001")),
            ("restore_via_steam", lambda: client.restore_via_steam("900001")),
            ("fix_codecs", lambda: client.fix_codecs("900001")),
        ):
            ticket = call()
            assert set(ticket) == set(TICKET_KEYS)
            assert ticket["method"] == method
            assert ticket["status"] == "queued"
            job = client.wait_job(ticket["job_id"], timeout=3)
            for key in JOB_KEYS:
                assert key in job
            assert job["status"] == "succeeded"
            assert job["result"]["success"] is True

        args, _kwargs = service.apply_patch.call_args
        assert args[0] == "900001"
        args, _kwargs = service.restore_backup.call_args
        assert args[0] == "900001"
        args, _kwargs = service.restore_via_steam.call_args
        assert args[0] == "900001"
        args, _kwargs = service.fix_codecs.call_args
        assert args[0] == "900001"

        jobs = client.list_jobs()
        assert isinstance(jobs, list)
        assert len(jobs) == 5
        assert all(set(JOB_KEYS) <= set(item) for item in jobs)

        missing = client.get_job("missing-id")
        assert missing["status"] == "missing"
        assert missing["job_id"] == "missing-id"
    finally:
        server.stop()
