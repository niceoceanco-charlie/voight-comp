"""Lets you run Voight Comp as `python -m voight_comp`, which works even if the `voight` command can't find the code."""
from .cli import main

raise SystemExit(main())
