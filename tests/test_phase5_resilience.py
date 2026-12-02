"""Tests for Phase 5 (Boot Resilience, Disk Guard, Systemd Integration, IP Decoupling)."""

from __future__ import annotations

import collections
from pathlib import Path
from unittest.mock import patch

import pytest

from quantara.factory.disk_guard import (
    DiskPressurePausedException,
    assert_disk_headroom,
    check_disk_guard,
)
from quantara.factory.network_guard import (
    NetworkEgressPolicy,
    get_forbidden_destination_ips,
)

# Mock namedtuple matching shutil.disk_usage return format
_usage_nt = collections.namedtuple("_usage_nt", "total used free")


class TestDiskGuard:
    """Test disk guard status, threshold transitions, and pause assertions."""

    def test_disk_guard_normal_state(self) -> None:
        # 50GB total, 25GB used (50% utilization)
        fake_usage = _usage_nt(total=50 * 1024**3, used=25 * 1024**3, free=25 * 1024**3)
        with patch("shutil.disk_usage", return_value=fake_usage):
            status = check_disk_guard("/mock/path")
            assert status.state == "OK"
            assert status.allowed is True
            assert status.percent_used == 50.0
            assert status.free_gb == 25.0
            # Should not raise
            assert_disk_headroom("/mock/path")

    def test_disk_guard_warning_threshold(self) -> None:
        # 100GB total, 88GB used (88% utilization -> between 85% and 92%)
        fake_usage = _usage_nt(total=100 * 1024**3, used=88 * 1024**3, free=12 * 1024**3)
        with patch("shutil.disk_usage", return_value=fake_usage):
            status = check_disk_guard("/mock/path")
            assert status.state == "WARNING"
            assert status.allowed is True
            assert status.percent_used == 88.0
            assert "WARNING" in status.message
            # Sprints still allowed during warning
            assert_disk_headroom("/mock/path")

    def test_disk_guard_pause_threshold(self) -> None:
        # 100GB total, 94GB used (94% utilization -> exceeds 92%)
        fake_usage = _usage_nt(total=100 * 1024**3, used=94 * 1024**3, free=6 * 1024**3)
        with patch("shutil.disk_usage", return_value=fake_usage):
            status = check_disk_guard("/mock/path")
            assert status.state == "PAUSED"
            assert status.allowed is False
            assert status.percent_used == 94.0
            assert "CRITICAL DISK PRESSURE" in status.message

            # Sprints must be aborted/paused
            with pytest.raises(DiskPressurePausedException) as exc_info:
                assert_disk_headroom("/mock/path")
            assert "exceeds pause threshold" in str(exc_info.value)


class TestIPDecouplingAndNetworkGuard:
    """Test dynamic gateway IP address configuration and network egress enforcement."""

    def test_forbidden_ips_incorporate_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("QUANTARA_GATEWAY_HOST", "203.0.113.11")
        monkeypatch.setenv("QUANTARA_GATEWAY_INTERNAL_IP", "127.0.0.1")
        monkeypatch.setenv("QUANTARA_LEGACY_GATEWAY_HOST", "203.0.113.10")
        monkeypatch.setenv("GATEWAY_VPS_IP", "192.168.100.50")

        forbidden = get_forbidden_destination_ips()
        assert "203.0.113.11" in forbidden
        assert "127.0.0.1" in forbidden
        assert "203.0.113.10" in forbidden
        assert "192.168.100.50" in forbidden

    def test_network_egress_policy_blocks_gateway_and_broker_ports(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("QUANTARA_GATEWAY_HOST", "203.0.113.11")
        policy = NetworkEgressPolicy()

        # Block direct IP access to live gateway
        with pytest.raises(PermissionError) as exc_info:
            policy.validate_destination("203.0.113.11", 443)
        assert "Security Egress Violation: Direct connection to Live Gateway" in str(exc_info.value)

        # Block broker execution port 8001
        with pytest.raises(PermissionError) as exc_info2:
            policy.validate_destination("localhost", 8001)
        assert "broker execution port 8001" in str(exc_info2.value)


class TestSystemdUnitsAndResilienceFiles:
    """Verify systemd service unit files and configuration snippets."""

    @pytest.fixture
    def deploy_dir(self) -> Path:
        return Path(__file__).resolve().parent.parent / "deploy"

    def test_all_five_systemd_units_exist(self, deploy_dir: Path) -> None:
        systemd_dir = deploy_dir / "systemd"
        expected_units = [
            "quantara-hermes-orchestrator.service",
            "quantara-strategy-crawler.service",
            "quantara-admin-bot.service",
            "quantara-discord.service",
            "quantara-strategy-bot.service",
        ]
        for unit in expected_units:
            file_path = systemd_dir / unit
            assert file_path.exists(), f"Missing required systemd unit file: {unit}"
            content = file_path.read_text(encoding="utf-8")
            # Verify required directives
            assert "Restart=on-failure" in content
            assert "RestartSec=" in content
            assert "After=postgresql.service network-online.target" in content
            assert "EnvironmentFile=" in content
            assert "LimitNOFILE=65536" in content
            assert "git -C /opt/quantara rev-parse HEAD" in content

    def test_logrotate_and_journald_snippets_exist(self, deploy_dir: Path) -> None:
        logrotate_file = deploy_dir / "logrotate" / "quantara-logs"
        assert logrotate_file.exists()
        lr_content = logrotate_file.read_text(encoding="utf-8")
        assert "copytruncate" in lr_content
        assert "maxsize 50M" in lr_content

        journald_file = deploy_dir / "systemd" / "journald-quantara.conf"
        assert journald_file.exists()
        jd_content = journald_file.read_text(encoding="utf-8")
        assert "SystemMaxUse=500M" in jd_content
        assert "SystemKeepFree=2G" in jd_content


class TestPostBootDiagnosticChecks:
    """Verify individual diagnostic components of scripts/post_boot_check.py."""

    def test_post_boot_checks_can_be_imported_and_run(self) -> None:
        import sys
        repo_root = Path(__file__).resolve().parent.parent
        if str(repo_root) not in sys.path:
            sys.path.insert(0, str(repo_root))

        from scripts.post_boot_check import (
            check_database,
            check_disk_headroom,
            check_last_sprint,
            check_scope_validity,
        )

        db_res = check_database()
        assert "pass" in db_res
        assert "status" in db_res

        disk_res = check_disk_headroom()
        assert "pass" in disk_res
        assert "status" in disk_res

        scope_res = check_scope_validity()
        assert "pass" in scope_res
        assert "status" in scope_res
        assert scope_res["pass"] is True

        sprint_res = check_last_sprint()
        assert "pass" in sprint_res
        assert "status" in sprint_res
