"""Server program: a public node with no wallet, dashboard or mining."""
import sys

import sterling

if __name__ == "__main__":
    sterling.main(["--server", *sys.argv[1:]])
