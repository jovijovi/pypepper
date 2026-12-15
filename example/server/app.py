from fastapi import FastAPI

from pypepper.common import system
from pypepper.common.config import config
from pypepper.common.log import log
from pypepper.logo import logo
from pypepper.network.http import server
from pypepper.network.http.interfaces import ITaskHandler
from pypepper.scheduler.store import setup_from_config as setup_job_store_from_config


def biz1() -> str:
    log.request_id().debug("biz1")
    return "biz1"


def biz2() -> str:
    log.request_id().info("biz2")
    return "biz2"


def register_biz_api(app: FastAPI) -> None:
    app.get("/api/v1/biz1")(biz1)
    app.post("/api/v1/biz2")(biz2)


class AppHandlers(ITaskHandler):
    def register_handlers(self, app: FastAPI) -> None:
        register_biz_api(app)

    def use_middleware(self, app: FastAPI) -> None:
        pass


app_handlers = AppHandlers()


def main() -> None:
    log.logo(logo)
    system.handle_signals()
    config.load_config()
    setup_job_store_from_config(config.get_yml_config())

    server.run(app_handlers)


if __name__ == "__main__":
    main()
