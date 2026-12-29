"""Package only runtime code and browser assets into a fresh release directory."""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_MODULES = (
    "finance_hub", "invest_analytics", "invest_client", "invest_credentials", "invest_historical",
    "invest_history", "invest_home", "invest_ledger", "invest_market", "invest_payouts", "invest_references",
    "invest_store", "invest_streams", "invest_sync", "invest_timeline", "invest_updates", "invest_workspace",
    "ledger_sync", "openai_subscription_research", "spending", "subscription_ai", "subscription_forecast",
    "subscriptions", "sync_service",
    "invest_strategy", "invest_plan", "invest_orders", "invest_replenish",
)


def package(destination):
    destination.mkdir(parents=True)
    for name in RUNTIME_MODULES:
        shutil.copyfile(ROOT / f"{name}.py", destination / f"{name}.py")
    shutil.copyfile(ROOT / "requirements.txt", destination / "requirements.txt")
    (destination / "toinex").mkdir()
    for name in ("__init__.py", "auth.py", "cli.py", "overview.py", "portal.py", "steps.py",
                 "access.js", "access.css", "index.html", "workspace.py", "workspace.js", "owner_socket.py"):
        shutil.copyfile(ROOT / "toinex" / name, destination / "toinex" / name)
    (destination / "web").mkdir()
    shutil.copyfile(ROOT / "web/OFL.txt", destination / "web/OFL.txt")
    for path in (ROOT / "web").iterdir():
        if path.is_file() and path.suffix in {".js", ".css", ".html", ".ico", ".ttf"}:
            shutil.copyfile(path, destination / "web" / path.name)


if __name__ == "__main__":
    package(Path(sys.argv[1]))
