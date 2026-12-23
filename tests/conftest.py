import os
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent

os.chdir(ROOT) # The app opens its log files relative to the repo
sys.path.insert(0, str(ROOT))
