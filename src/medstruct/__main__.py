# Lets `python -m medstruct` run the command line.
# It exits with the code the command returns.
from medstruct.cli import main

raise SystemExit(main())
