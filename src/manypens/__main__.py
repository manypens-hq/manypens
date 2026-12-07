"""`python -m manypens`: the same as the command `manypens`."""

import sys

from .cli import main

sys.exit(main())
