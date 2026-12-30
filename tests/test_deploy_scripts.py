"""Скрипты деплоя: сохранение токена GitHub, чтение файла с токеном, проверки --check. GitHub заменён заглушкой curl."""
import gzip
import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SETUP = ROOT / "scripts" / "setup-token.sh"
DEPLOY = ROOT / "scripts" / "deploy.sh"
TOKEN = "github_pat_11TESTTOKEN0123456789_abcdefghijklmnopqrstuvwxyz"


@pytest.fixture
def box(tmp_path):
    """Окружение для запуска скриптов: своя папка для файла с токеном и заглушка curl, которая отвечает кодом FAKE_CURL_CODE."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "curl"
    shim.write_text('#!/bin/sh\ncat > "$SHIM_STDIN" 2>/dev/null\necho "${FAKE_CURL_CODE:-200}"\n')
    shim.chmod(0o755)
    env_file = tmp_path / "etc" / "deploy.env"
    base = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "ADMIN_PASSWORD", "MIN_FREE_MB")}
    base.update(PATH=f"{bindir}:{os.environ['PATH']}", DEPLOY_ENV_FILE=str(env_file), SHIM_STDIN=str(tmp_path / "curl_stdin"))

    def run(script, *args, stdin="", **extra):
        env = {**base, **{k: str(v) for k, v in extra.items()}}
        return subprocess.run(["bash", str(script), *args], input=stdin, capture_output=True, text=True, env=env, timeout=60)

    run.env_file = env_file
    run.tmp = tmp_path
    return run


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


# ---------------------------------------------------------------- setup-token.sh

def test_setup_saves_token_with_safe_permissions(box):
    r = box(SETUP, stdin=TOKEN + "\n")
    assert r.returncode == 0, r.stderr
    assert box.env_file.read_text() == f"GITHUB_TOKEN={TOKEN}\n"
    assert mode(box.env_file) == 0o600 and mode(box.env_file.parent) == 0o700
    assert TOKEN not in r.stdout + r.stderr and "...wxyz" in r.stdout                # в выводе только последние 4 символа


def test_setup_sends_token_via_stdin_not_arguments(box):
    box(SETUP, stdin=TOKEN + "\n")
    assert TOKEN in (box.tmp / "curl_stdin").read_text()                               # заголовок ушёл через stdin (-K -)


def test_setup_keeps_other_variables_and_replaces_old_token(box):
    box.env_file.parent.mkdir()
    box.env_file.write_text("# мой файл\nADMIN_PASSWORD=секрет\nGITHUB_TOKEN=github_pat_OLD\n")
    box.env_file.chmod(0o600)
    assert box(SETUP, stdin=TOKEN + "\n").returncode == 0
    lines = box.env_file.read_text().splitlines()
    assert lines.count(f"GITHUB_TOKEN={TOKEN}") == 1 and "ADMIN_PASSWORD=секрет" in lines and "# мой файл" in lines
    assert not any("OLD" in x for x in lines) and mode(box.env_file) == 0o600


@pytest.mark.parametrize("bad", ["", "   ", "abc123", "ghp_с_русской_буквой", "github_pat_ с пробелом внутри ;rm", "password"])
def test_setup_rejects_bad_tokens(box, bad):
    r = box(SETUP, stdin=bad + "\n")
    assert r.returncode != 0 and not box.env_file.exists()


@pytest.mark.parametrize("code,fragment", [("401", "не принял"), ("404", "нет доступа"), ("403", "нет доступа"), ("000", "связаться")])
def test_setup_does_not_save_token_github_rejects(box, code, fragment):
    r = box(SETUP, stdin=TOKEN + "\n", FAKE_CURL_CODE=code)
    assert r.returncode != 0 and fragment in r.stderr and not box.env_file.exists()
    assert TOKEN not in r.stdout + r.stderr


def test_setup_rejected_token_leaves_existing_file_untouched(box):
    box.env_file.parent.mkdir()
    box.env_file.write_text("GITHUB_TOKEN=github_pat_KEEP\n")
    box.env_file.chmod(0o600)
    assert box(SETUP, stdin=TOKEN + "\n", FAKE_CURL_CODE="401").returncode != 0
    assert box.env_file.read_text() == "GITHUB_TOKEN=github_pat_KEEP\n"


def test_setup_no_verify_skips_github(box):
    r = box(SETUP, "--no-verify", stdin=TOKEN + "\n", FAKE_CURL_CODE="401")
    assert r.returncode == 0 and TOKEN in box.env_file.read_text() and not (box.tmp / "curl_stdin").exists()


def test_setup_remove(box):
    box.env_file.parent.mkdir()
    box.env_file.write_text("ADMIN_PASSWORD=x\nGITHUB_TOKEN=github_pat_OLD\n")
    box.env_file.chmod(0o600)
    assert box(SETUP, "--remove").returncode == 0
    assert box.env_file.read_text() == "ADMIN_PASSWORD=x\n" and mode(box.env_file) == 0o600
    box.env_file.write_text("GITHUB_TOKEN=github_pat_OLD\n")
    assert box(SETUP, "--remove").returncode == 0 and not box.env_file.exists()      # кроме токена ничего не было: файл удалён
    assert box(SETUP, "--remove").returncode == 0                                    # повторный запуск безопасен


def test_setup_unknown_option(box):
    assert box(SETUP, "--zzz").returncode != 0


# ---------------------------------------------------------------- deploy.sh --check

def write_env(box, text, perms=0o600):
    box.env_file.parent.mkdir(exist_ok=True)
    box.env_file.write_text(text)
    box.env_file.chmod(perms)


def test_check_uses_token_from_file(box):
    write_env(box, f"GITHUB_TOKEN={TOKEN}\n")
    r = box(DEPLOY, "--check", MIN_FREE_MB=1)
    assert r.returncode == 0, r.stderr
    assert "Токен GitHub: ok" in r.stdout and "Всё готово" in r.stdout
    assert TOKEN in (box.tmp / "curl_stdin").read_text()                              # токен из файла дошёл до проверки


@pytest.mark.parametrize("line", [f'GITHUB_TOKEN="{TOKEN}"', f"GITHUB_TOKEN='{TOKEN}'", f"GITHUB_TOKEN={TOKEN}\r"])
def test_check_reads_quotes_and_windows_line_endings(box, line):
    write_env(box, "# комментарий\n\n" + line + "\n")
    assert box(DEPLOY, "--check", MIN_FREE_MB=1).returncode == 0
    assert (box.tmp / "curl_stdin").read_text().strip() == f'header = "Authorization: Bearer {TOKEN}"'


def test_check_environment_variable_beats_file(box):
    write_env(box, "GITHUB_TOKEN=github_pat_FROMFILE\n")
    box(DEPLOY, "--check", MIN_FREE_MB=1, GITHUB_TOKEN="github_pat_FROMENV")
    assert "FROMENV" in (box.tmp / "curl_stdin").read_text()


def test_check_refuses_file_readable_by_others(box):
    write_env(box, f"GITHUB_TOKEN={TOKEN}\n", perms=0o644)
    r = box(DEPLOY, "--check", MIN_FREE_MB=1)
    assert r.returncode != 0 and "chmod 600" in r.stderr and TOKEN not in r.stdout + r.stderr


def test_check_does_not_execute_file_contents(box):
    marker = box.tmp / "pwned"
    write_env(box, f"GITHUB_TOKEN=github_pat_X; touch {marker}\nADMIN_PASSWORD=$(touch {marker})\n")
    box(DEPLOY, "--check", MIN_FREE_MB=1)
    assert not marker.exists()


def test_check_without_token_on_private_repo(box):
    r = box(DEPLOY, "--check", MIN_FREE_MB=1, FAKE_CURL_CODE="404")
    assert r.returncode != 0 and "setup-token.sh" in r.stderr and "Деплой пока запускать не стоит" in r.stderr


def test_check_without_token_on_public_repo(box):
    r = box(DEPLOY, "--check", MIN_FREE_MB=1, FAKE_CURL_CODE="200")
    assert r.returncode == 0 and "репозиторий открыт" in r.stdout


def test_check_revoked_token(box):
    write_env(box, f"GITHUB_TOKEN={TOKEN}\n")
    r = box(DEPLOY, "--check", MIN_FREE_MB=1, FAKE_CURL_CODE="401")
    assert r.returncode != 0 and "неверный или отозван" in r.stderr


def test_check_low_disk_space(box):
    write_env(box, f"GITHUB_TOKEN={TOKEN}\n")
    r = box(DEPLOY, "--check", MIN_FREE_MB=999999999)
    assert r.returncode != 0 and "Мало места на диске" in r.stderr and "docker builder prune" in r.stderr
    assert "Токен GitHub: ok" in r.stdout                                             # обе проверки выполняются независимо


def test_deploy_help_and_unknown_option_still_work(box):
    assert box(DEPLOY, "--help").returncode == 0
    assert "--check" in box(DEPLOY, "--help").stdout and "MIN_FREE_MB" in box(DEPLOY, "--help").stdout
    assert box(DEPLOY, "--zzz").returncode != 0


def test_scripts_are_executable_and_syntax_ok():
    for script in (SETUP, DEPLOY):
        assert os.access(script, os.X_OK)
        assert subprocess.run(["bash", "-n", str(script)]).returncode == 0


def test_example_file_has_no_real_token_and_real_file_is_ignored():
    example = (ROOT / "deploy.env.example").read_text()
    import re
    assert "GITHUB_TOKEN=\n" in example and not re.search(r"github_pat_[A-Za-z0-9_]{10,}", example)
    assert "deploy.env" in (ROOT / ".gitignore").read_text().splitlines()


def test_backup_keeps_last_good_dump_on_failure(tmp_path):
    (tmp_path / ".env").write_text("POSTGRES_USER=example\nPOSTGRES_DB=example\n")
    docker = tmp_path / "docker"
    docker.write_text('#!/bin/sh\necho "$DUMP"\nexit "$DUMP_STATUS"\n')
    docker.chmod(0o755)
    backups = tmp_path / "backups"

    def backup(data, status):
        env = dict(os.environ, BACKUP_DIR=str(backups), PATH=f"{tmp_path}:{os.environ['PATH']}",
                   DUMP=data, DUMP_STATUS=str(status))
        return subprocess.run(["bash", str(ROOT / "scripts" / "backup.sh")],
                              env=env, cwd=tmp_path, capture_output=True, timeout=30)

    assert backup("complete", 0).returncode == 0
    archive, = backups.glob("db-*.sql.gz")
    assert gzip.decompress(archive.read_bytes()) == b"complete\n"
    assert mode(archive) == 0o600
    assert backup("partial", 1).returncode != 0
    assert list(backups.iterdir()) == [archive]
    assert gzip.decompress(archive.read_bytes()) == b"complete\n"
