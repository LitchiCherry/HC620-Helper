#!/usr/bin/env python3
"""Keep the notices served by About identical to the distributed originals."""
from pathlib import Path
import shutil

root = Path(__file__).resolve().parents[1]
destination = root/'app/www/licenses'
destination.mkdir(parents=True, exist_ok=True)
shutil.copyfile(root/'LICENSE', destination/'MIT.txt')
shutil.copyfile(root/'THIRD_PARTY_NOTICES.md', destination/'THIRD_PARTY_NOTICES.md')
for file in (root/'licenses').glob('*.txt'):
    shutil.copyfile(file, destination/file.name)
