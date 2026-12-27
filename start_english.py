"""Start the Singapore fleet demo with its own database and local ports."""

import os

if __name__ == "__main__":
    os.environ["VIOT_LANG"] = "en"
    from demo.run import main

    main()
