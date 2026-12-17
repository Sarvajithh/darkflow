"""Control the simulated-customer order generator.

  python -m scripts.generator on                 # every 5 min, orders follow the demand forecast
  python -m scripts.generator off
  python -m scripts.generator burst 6            # 6 orders per store right now
  python -m scripts.generator burst 4 DS-SAKET   # 4 orders at one store
"""

import json
import sys

from scripts.common import get_config, invoke, set_config


def main() -> None:
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    if args[0] in ("on", "off"):
        cfg = get_config("order_generator")
        cfg["enabled"] = args[0] == "on"
        set_config("order_generator", cfg)
        print(f"Generator {args[0]} (takes effect within ~5 minutes: Lambdas cache config)")
    elif args[0] == "burst":
        payload = {"burst": int(args[1]) if len(args) > 1 else 3}
        if len(args) > 2:
            payload["store_id"] = args[2]
        print(json.dumps(invoke("OrderGenerator", payload), indent=2))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
