import array
import json
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
APP = ROOT / "voicevox_engine_addon"
SLUG = "local_voicevox_engine_addon"
ENGINE = "http://127.0.0.1:50021"


def check_audio(path):
    with wave.open(str(path), "rb") as wav:
        frames = wav.getnframes()
        duration = frames / wav.getframerate()
        data = wav.readframes(frames)
        if wav.getsampwidth() != 2 or len(data) != frames * wav.getnchannels() * 2:
            raise ValueError("WAVの形式またはデータ長が不正です")
        samples = array.array("h", data)
        if sys.byteorder != "little":
            samples.byteswap()
        if duration < 0.5 or max(samples, default=0) - min(samples, default=0) < 64:
            raise ValueError("音声が短すぎるか、ほぼ無音です")
        return duration


def wait_for(label, probe, seconds):
    print(label, flush=True)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if probe():
            return
        time.sleep(3)
    raise TimeoutError(label + "で時間切れになりました")


def run():
    out = Path(tempfile.mkdtemp(prefix="voicevox-", dir=ROOT / "test-results"))
    print(f"出力先: {out}", flush=True)
    version = re.search(r'^ENV VERSION=(\S+)$', (APP / "Dockerfile").read_text(), re.M)[1]
    app_version = re.search(r'^version: "([^"]+)"', (APP / "config.yaml").read_text(), re.M)[1]
    image = json.loads((ROOT / ".devcontainer/devcontainer.json").read_text())["image"]
    container = out.name

    def command(*args, timeout=60, check=True, body=None):
        result = subprocess.run(["docker", *args], input=body, capture_output=True, timeout=timeout)
        if check and result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace")[-1500:] or
                               result.stdout.decode(errors="replace")[-1000:] or "Dockerの実行に失敗しました")
        return result.stdout

    def inside(*args, **kwargs):
        return command("exec", "-i", container, *args, **kwargs)

    def ha(*args):
        return json.loads(inside("ha", *args, "--raw-json"))["data"]

    def ready():
        try:
            return (ha("info")["state"] == "running" and
                    ha("core", "info")["version"] != "landingpage" and
                    inside("curl", "-fsS", "-o", "/dev/null", "--max-time", "4",
                           "-w", "%{http_code}", "http://127.0.0.1:8123/") in (b"200", b"302", b"307"))
        except (RuntimeError, KeyError, ValueError):
            return False

    def api(endpoint, *args, body=None):
        return inside("curl", "-sS", "--fail-with-body", "--max-time", "90",
                      *args, ENGINE + endpoint, body=body, timeout=100)

    def check_version():
        actual = json.loads(api("/version"))
        if actual != version:
            raise ValueError(f"エンジンのバージョンが異なります。期待値 {version}、実測値 {actual}")

    def started():
        if ha("apps", "info", SLUG)["state"] != "started":
            raise RuntimeError("アプリが起動後に停止しました")
        try:
            check_version()
            return True
        except RuntimeError:
            return False

    print("テスト専用の開発コンテナを起動しています", flush=True)
    cid = command("run", "--rm", "-dt", "--privileged", "--name", container,
                  "-v", "/var/lib/docker", "-v", "/mnt/supervisor", image,
                  "sleep", "infinity", timeout=600).decode().strip()
    try:
        command("cp", str(APP), container + ":/tmp/")
        command("cp", str(HERE / "start.sh"), container + ":/tmp/start.sh")
        command("exec", "-dt", container, "bash", "-c",
                "bash /tmp/start.sh > /tmp/supervisor.log 2>&1")
        wait_for("Home Assistantの起動を待っています", ready, 600)
        info = ha("apps", "info", SLUG)
        if info["repository"] != "local" or not info["build"] or info["version_latest"] != app_version:
            raise ValueError("ローカルのアプリ設定を確認できません")
        print(f"開発版 {app_version} をビルドしています", flush=True)
        # 開発コンテナにはsystemdがないため、該当する警告だけの場合に限定する。
        bypass = ha("resolution", "info")["unhealthy"] == ["docker_gateway_unprotected"]
        if bypass:
            inside("ha", "jobs", "options", "--ignore-conditions", "healthy")
        try:
            inside("ha", "apps", "install", SLUG, "--no-progress", timeout=1200)
        finally:
            if bypass:
                inside("ha", "jobs", "reset")
        inside("ha", "apps", "start", SLUG, "--no-progress", timeout=180)
        wait_for(f"エンジン {version} の起動を待っています", started, 120)
        print("テスト音声を合成しています", flush=True)
        params = urlencode({"speaker": 1, "text": "こんにちは。音声合成のテストです。"})
        query = api("/audio_query?" + params, "-X", "POST")
        if not json.loads(query)["accent_phrases"]:
            raise ValueError("読み上げ用のアクセント句が空です")
        audio = api("/synthesis?speaker=1", "-H", "Content-Type: application/json",
                    "--data-binary", "@-", body=query)
        path = out / "test.wav"
        path.write_bytes(audio)
        duration = check_audio(path)
        check_version()
        state = ha("apps", "info", SLUG)
        if state["state"] != "started" or state["version"] != app_version:
            raise ValueError("合成後のアプリの状態またはバージョンが不正です")
        logs = inside("ha", "apps", "logs", SLUG).decode(errors="replace")
        (out / "app.log").write_text(logs)
        if re.search(r"\b(ERROR|CRITICAL|FATAL)\b|Traceback \(most recent call last\)", logs, re.I):
            raise RuntimeError("アプリのログにエラーがあります")
        print(f"成功: アプリ {app_version}、エンジン {version}、{duration:.2f}秒、{path}")
    except Exception:
        command("cp", container + ":/tmp/supervisor.log", str(out / "supervisor.log"), check=False)
        if not (out / "app.log").exists():
            (out / "app.log").write_bytes(inside("ha", "apps", "logs", SLUG, check=False))
        raise
    finally:
        command("rm", "-fv", cid)


if __name__ == "__main__":
    try:
        (ROOT / "test-results").mkdir(exist_ok=True)
        run()
    except (Exception, KeyboardInterrupt) as error:
        print(f"テスト失敗: {error}", file=sys.stderr)
        sys.exit(1)
