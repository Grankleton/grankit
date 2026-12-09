import webbrowser

import uvicorn

from . import config

if __name__ == "__main__":
    url = f"http://{config.HOST}:{config.PORT}"
    print(f"\n  GrankIT running at {url}\n")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    uvicorn.run("grankit.app:app", host=config.HOST, port=config.PORT, log_level="warning")
