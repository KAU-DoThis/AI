"""Stage the frozen D8 + Qwen model mount from local artifacts. No downloads, no training."""
import argparse
import hashlib
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
D8 = ROOT / "tools/mindmap/training/artifacts/fintris-recall-ko-v2/selected.pt"
CACHE = Path.home() / ".cache/huggingface/hub/models--Qwen--Qwen3-Embedding-0.6B/snapshots" / REVISION
DIGESTS = {
    "mindmap/selected.pt": "778854d67a5177b833470d9c307ccd48d115be744a0bc30be1e0995bc3d40505",
    "qwen3/model.safetensors": "0437e45c94563b09e13cb7a64478fc406947a93cb34a7e05870fc8dcd48e23fd",
    "qwen3/config.json": "b5bf1f51fc45be473a54718cef92448d90a1be001bf9b9a44b8c7f10a19feaa9",
    "qwen3/tokenizer.json": "def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a",
    "qwen3/tokenizer_config.json": "253153d0738ceb4c668d2eff957714dd2bea0b56de772a9fdccd96cbf517e6a0",
    "qwen3/merges.txt": "8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5",
    "qwen3/vocab.json": "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
}


def check(path, expected):
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {path.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, default=ROOT / "models")
    parser.add_argument("--checkpoint", type=Path, default=D8)
    parser.add_argument("--snapshot", type=Path, default=CACHE)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    total = 0
    for name, expected in DIGESTS.items():
        target = args.destination / name
        if not target.exists() and not args.verify_only:
            source = args.checkpoint if name.startswith("mindmap/") else args.snapshot / target.name
            check(source, expected)
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open("rb") as reader, target.open("xb") as writer:
                shutil.copyfileobj(reader, writer, length=2**20)
        check(target, expected)
        total += target.stat().st_size
        print(expected, name)
    print(f"Verified {total:,} bytes")


if __name__ == "__main__":
    main()
