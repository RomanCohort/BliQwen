"""Switch the existing scheduler's generator after verifying an isolated SYSTEM render."""
import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4


APP = Path(__file__).resolve().parent
ROOT = APP.parent
OLD = '''    r = subprocess.run([PY, "-X", "utf8", os.path.join(ROOT, "daily_pipeline.py"),
                        "--reuse-assets"],
                       cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=2400)'''
NEW = '''    generator = os.path.join(ROOT, {release!r}, "production.py")
    r = subprocess.run([PY, "-X", "utf8", generator, "--batch", batch],
                        cwd=ROOT, capture_output=True, text=True,
                        encoding="utf-8", errors="replace")'''


def main(proof_path, expected_hash):
    proof_path = proof_path.resolve(strict=True)
    if not proof_path.is_relative_to(APP / 'smoke-turbo') or proof_path.name != 'reviewed-result.json':
        raise ValueError('Expected a reviewed result from the isolated test')
    proof = json.loads(proof_path.read_text(encoding='utf-8'))
    video = (proof_path.parent / proof['video']).resolve(strict=True)
    checks = proof.get('checks', {})
    if not (video.is_relative_to(proof_path.parent) and video.is_file() and
            proof.get('engine', {}).get('renderer') == 'remotion' and
            type(proof.get('director', {}).get('pass')) is bool and
            all(checks.get(key) is True for key in ('audio_present', 'duration_ok', 'resolution_ok',
                                                   'engine_ok', 'motion_ok', 'subtitle_eq_voice'))):
        raise ValueError('SYSTEM smoke run has not passed all required checks')

    target = ROOT / 'run_daily.py'
    original = target.read_bytes()
    if hashlib.sha256(original).hexdigest() != expected_hash.lower():
        raise ValueError('Scheduler source changed since inspection')
    text = original.decode('utf-8-sig').replace('\r\n', '\n')
    if text.count(OLD) != 1:
        raise ValueError('Expected old generator call exactly once')
    updated = text.replace(OLD, NEW.format(release=APP.name))
    gate = 'and checks.get("motion_ok") is True):'
    if updated.count(gate) != 1:
        raise ValueError('Expected the sender approval gate exactly once')
    updated = updated.replace(gate, 'and checks.get("motion_ok") is True\n'
                              '            and (m.get("engine") or {}).get("renderer") == "remotion"\n'
                              '            and m.get("date") == batch and m.get("paper") == paper_item.get("arxiv_id")):')
    compile(updated, str(target), 'exec')
    backup = target.with_name(f'run_daily.py.before-remotion-{date.today()}-{uuid4().hex[:8]}')
    shutil.copy2(target, backup)
    pending = target.with_name(f'run_daily.py.{uuid4().hex[:8]}.pending')
    pending.write_text(updated, encoding='utf-8', newline='\n')
    os.replace(pending, target)
    print(f'ACTIVE={APP / "production.py"}\nBACKUP={backup}')


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('proof_path', type=Path)
    cli.add_argument('expected_sha256')
    options = cli.parse_args()
    main(options.proof_path, options.expected_sha256)
