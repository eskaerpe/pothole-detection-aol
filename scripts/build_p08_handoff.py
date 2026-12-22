"""Build a local P08 validation-only release; no installation or upload."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.p08_handoff import build

parser = argparse.ArgumentParser()
parser.add_argument('--data-root', required=True)
parser.add_argument('--model', required=True)
parser.add_argument('--output', required=True)
parser.add_argument('--manifest-sha256', required=True)
parser.add_argument('--model-sha256', required=True)
parser.add_argument('--revision', required=True)
args = parser.parse_args()
print('Trusted release SHA-256 (retain separately):', build(args.data_root, args.model, args.output, args.manifest_sha256, args.model_sha256, args.revision))
