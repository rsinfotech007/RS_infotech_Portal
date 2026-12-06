import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from portal import create_gateway  # noqa: E402

application = create_gateway()
