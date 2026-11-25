"""Process lifecycle: draining before shutdown (DEPLOYMENT.md 10)."""

import logging

logger = logging.getLogger(__name__)


class DrainState:
    """Set on SIGTERM; `/ready` then reports 503 so the load balancer stops routing here."""

    def __init__(self) -> None:
        self._draining = False

    @property
    def draining(self) -> bool:
        return self._draining

    def start(self) -> None:
        if not self._draining:
            self._draining = True
            logger.info("draining started")


# One per process: the server's signal handling and the app share it.
PROCESS_DRAIN = DrainState()
