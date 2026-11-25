"""Run tenant work in one transaction; a `CommittedRejection` is answered after commit."""

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext
from appointments.errors import CommittedRejection


async def in_transaction[T](
    ctx: TenantContext, work: Callable[[AsyncConnection], Awaitable[T]]
) -> T:
    rejection: CommittedRejection
    async with ctx.transaction() as conn:
        try:
            return await work(conn)
        except CommittedRejection as error:
            rejection = error
    raise rejection
