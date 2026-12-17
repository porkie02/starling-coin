"""Server program: a public node with no wallet, dashboard or mining."""
import sys

import starlingcoin

if __name__ == "__main__":
    starlingcoin.main(["--server", *sys.argv[1:]])
