import math
from datetime import UTC, datetime, time, timedelta
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus 

DAILY_CREATION_LIMIT =1000

class CreationQuotaExceeded(Exception):

    def __init__(self,retry_after: int) -> None:
        super().__init__("daily creation quota reached")
        self.retry_after = retry_after

    def _require_transaction(connection: psycopg.Connection) -> None:
        if connection.info.transaction_status != TransactionStatus.INTRANS:
            raise RuntimeError("creation quota check must run inside the caller's open transaction")