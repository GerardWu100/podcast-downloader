"""Regression tests for strict runtime configuration validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from podcast_downloader.config import (
    DEFAULT_DOWNLOAD_TIMEOUT_SECONDS,
    DEFAULT_SCHEDULED_RUN_HOUR,
    DEFAULT_SCHEDULED_RUN_INTERVAL_DAYS,
    ConfigError,
    load_config,
)


def write_config(config_file: Path, body: str) -> None:
    """Write a minimal config file for one validation case.

    Parameters
    ----------
    config_file:
        Temporary ``config.toml`` path used by the test.
    body:
        TOML lines, one ``name = value`` setting each.
    """
    config_file.write_text(f"{body}\n", encoding="utf-8")


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        ("channel_count", "0", "channel_count must be at least 1"),
        ("channel_count", "-1", "channel_count must be at least 1"),
        (
            "min_channel_video_age_hours",
            "-1",
            "min_channel_video_age_hours must be at least 0",
        ),
        ("delay_seconds", "-0.1", "delay_seconds must be at least 0"),
        ("retention_days", "0", "retention_days must be at least 1"),
        ("retention_days", "-1", "retention_days must be at least 1"),
        ("scheduled_run_hour", "24", "scheduled_run_hour must be between 0 and 23"),
        ("scheduled_run_hour", "-1", "scheduled_run_hour must be between 0 and 23"),
        (
            "scheduled_run_interval_days",
            "0",
            "scheduled_run_interval_days must be at least 1",
        ),
        ("volume_target_lufs", "-4", "volume_target_lufs must be between -70 and -5"),
        ("volume_target_lufs", "-71", "volume_target_lufs must be between -70 and -5"),
    ],
)
def test_load_config_rejects_out_of_range_numeric_values(
    tmp_path: Path,
    key: str,
    value: str,
    message: str,
) -> None:
    """Numeric config values should fail fast when outside accepted ranges."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, f"{key} = {value}")

    with pytest.raises(ConfigError, match=message):
        load_config(config_file, tmp_path)


@pytest.mark.parametrize(
    "key",
    [
        "urls_file",
        "output_dir",
        "intermediate_dir",
        "log_file",
        "downloaded_urls_file",
        "bypass_age_check_file",
        "cookies_file",
    ],
)
def test_load_config_rejects_blank_path_values(tmp_path: Path, key: str) -> None:
    """Configured path strings should not collapse to the project directory."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, f'{key} = "   "')

    with pytest.raises(ConfigError, match=f"{key} must not be blank"):
        load_config(config_file, tmp_path)


def test_load_config_rejects_blank_download_directory_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Docker download-directory override should not be blank."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1")
    monkeypatch.setenv("PODCAST_DOWNLOAD_DIR", "   ")

    with pytest.raises(ConfigError, match="PODCAST_DOWNLOAD_DIR must not be blank"):
        load_config(config_file, tmp_path)


def test_load_config_rejects_blank_intermediate_directory_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Docker intermediate-directory override should not be blank."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1")
    monkeypatch.setenv("PODCAST_INTERMEDIATE_DIR", "   ")

    with pytest.raises(
        ConfigError,
        match="PODCAST_INTERMEDIATE_DIR must not be blank",
    ):
        load_config(config_file, tmp_path)


def test_load_config_defaults_intermediate_dir_to_download_work(tmp_path: Path) -> None:
    """Local runs should keep scratch files out of the library folder by default."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1")

    config = load_config(config_file, tmp_path)

    assert config.intermediate_dir == tmp_path / "download_work"


def test_load_config_defaults_channel_count_to_two(tmp_path: Path) -> None:
    """The built-in polling depth should match the checked-in operating default."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "")

    config = load_config(config_file, tmp_path)

    assert config.channel_count == 2


def test_load_config_defaults_retention_to_thirty_days(tmp_path: Path) -> None:
    """The built-in retention window should match the checked-in operating default."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1")

    config = load_config(config_file, tmp_path)

    assert config.retention_days == 30


def test_volume_normalization_defaults_on_at_podcast_loudness(tmp_path: Path) -> None:
    """Every episode should be normalized to -16 LUFS unless turned off."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1")

    config = load_config(config_file, tmp_path)

    assert config.normalize_volume is True
    assert config.volume_target_lufs == -16.0


def test_volume_normalization_can_be_turned_off_and_retargeted(
    tmp_path: Path,
) -> None:
    """Both volume settings should be read from config.toml."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "normalize_volume = false\nvolume_target_lufs = -19")

    config = load_config(config_file, tmp_path)

    assert config.normalize_volume is False
    assert config.volume_target_lufs == -19.0


def test_load_config_defaults_always_use_cookies_to_true(tmp_path: Path) -> None:
    """YouTube cookies should default to always-on mode with alternate fallback."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1")

    config = load_config(config_file, tmp_path)

    assert config.always_use_cookies is True


def test_load_config_reads_always_use_cookies(tmp_path: Path) -> None:
    """The cookie strategy toggle reads a TOML boolean."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1\nalways_use_cookies = false")

    config = load_config(config_file, tmp_path)

    assert config.always_use_cookies is False


def test_download_timeout_seconds_defaults_to_generous_budget(tmp_path) -> None:
    """A full-length podcast needs far more than a few minutes to finish."""
    config_file = tmp_path / "config.toml"
    config_file.write_text("", encoding="utf-8")

    config = load_config(config_file, tmp_path)

    assert config.download_timeout_seconds == DEFAULT_DOWNLOAD_TIMEOUT_SECONDS
    assert config.download_timeout_seconds >= 3600


def test_download_timeout_seconds_is_configurable(tmp_path) -> None:
    """Operators on slow links must be able to raise the per-attempt budget."""
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        "download_timeout_seconds = 5400\n",
        encoding="utf-8",
    )

    config = load_config(config_file, tmp_path)

    assert config.download_timeout_seconds == 5400


def test_download_timeout_seconds_rejects_value_below_minimum(tmp_path) -> None:
    """A budget too short to finish any real download is a config mistake."""
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        "download_timeout_seconds = 5\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="download_timeout_seconds must be at least"):
        load_config(config_file, tmp_path)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf"])
def test_load_config_rejects_non_finite_delay(tmp_path: Path, value: str) -> None:
    """A delay must be a real finite duration that ``time.sleep`` can accept."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, f"delay_seconds = {value}")

    with pytest.raises(ConfigError, match="delay_seconds must be a finite number"):
        load_config(config_file, tmp_path)


def test_relative_environment_paths_resolve_from_data_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Relative Docker overrides must not depend on the terminal directory."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 1")
    monkeypatch.setenv("PODCAST_DOWNLOAD_DIR", "library")
    monkeypatch.setenv("PODCAST_INTERMEDIATE_DIR", "scratch")

    config = load_config(config_file, tmp_path)

    assert config.output_dir == tmp_path / "library"
    assert config.intermediate_dir == tmp_path / "scratch"


def test_explicit_cookie_path_is_preserved_before_file_exists(tmp_path: Path) -> None:
    """The web upload must be able to create the configured cookie path."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, 'cookies_file = "private/cookies.txt"')

    config = load_config(config_file, tmp_path)

    assert config.cookies_file == tmp_path / "private" / "cookies.txt"


def test_schedule_defaults_to_six_in_the_morning_every_other_day(
    tmp_path: Path,
) -> None:
    """A config file without the schedule keys keeps the shipped schedule."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "channel_count = 2")

    config = load_config(config_file, tmp_path)

    assert config.scheduled_run_hour == DEFAULT_SCHEDULED_RUN_HOUR == 6
    assert (
        config.scheduled_run_interval_days == DEFAULT_SCHEDULED_RUN_INTERVAL_DAYS == 2
    )


def test_schedule_can_be_moved_to_another_hour_and_cadence(tmp_path: Path) -> None:
    """Both schedule settings are read from config.toml."""
    config_file = tmp_path / "config.toml"
    write_config(
        config_file,
        "scheduled_run_hour = 23\nscheduled_run_interval_days = 7",
    )

    config = load_config(config_file, tmp_path)

    assert config.scheduled_run_hour == 23
    assert config.scheduled_run_interval_days == 7


def test_unparseable_config_raises_config_error(tmp_path: Path) -> None:
    """A duplicated key must reach the operator as a one-line startup error."""
    config_path = tmp_path / "config.toml"
    config_path.write_text("channel_count = 2\nchannel_count = 3\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="could not be parsed"):
        load_config(config_path, tmp_path)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ('retention_days = "30"', "retention_days must be a whole number"),
        ("retention_days = 30.5", "retention_days must be a whole number"),
        ("channel_count = true", "channel_count must be a whole number"),
        ('delay_seconds = "2"', "delay_seconds must be a number"),
        ('ytdlp_verbose = "true"', "ytdlp_verbose must be true or false"),
        ("always_use_cookies = 1", "always_use_cookies must be true or false"),
        ("urls_file = 5", "urls_file must be quoted text"),
    ],
)
def test_load_config_rejects_a_value_of_the_wrong_type(
    tmp_path: Path, line: str, message: str
) -> None:
    """A wrong type stops startup instead of falling back to the default."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, line)

    with pytest.raises(ConfigError, match=message):
        load_config(config_file, tmp_path)


def test_load_config_rejects_a_misspelled_setting(tmp_path: Path) -> None:
    """An unknown key is a typo; ignoring it would keep the default in force."""
    config_file = tmp_path / "config.toml"
    write_config(config_file, "retention_day = 5")

    with pytest.raises(ConfigError, match="unknown setting.*retention_day"):
        load_config(config_file, tmp_path)


def test_checked_in_config_loads(tmp_path: Path) -> None:
    """The shipped config.toml must parse and pass every check."""
    shipped_config = Path(__file__).resolve().parent.parent / "config.toml"

    config = load_config(shipped_config, tmp_path)

    assert config.retention_days == 30
