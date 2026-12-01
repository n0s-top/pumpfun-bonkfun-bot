"""Pre-buy check that refuses coins RugCheck scores too risky."""

from __future__ import annotations

from typing import TYPE_CHECKING

import aiohttp

from trading.checks.base import CheckContext, CheckUnavailable, PreBuyCheck

if TYPE_CHECKING:
    from interfaces.core import TokenInfo


class RugcheckCheck(PreBuyCheck):
    """Skip coins whose RugCheck summary is above configured risk limits.

    Uses the free GET /v1/tokens/{mint}/report/summary endpoint, which needs no
    API key. A missing report or API failure raises CheckUnavailable, so a
    required check skips the coin instead of guessing.
    """

    name = "rugcheck"
    reads_chain = True
    required_by_default = False

    def __init__(
        self,
        api_base: str = "https://api.rugcheck.xyz/v1",
        max_score_normalised: int | float = 40,
        max_raw_score: int | float = 1000,
        require_mint_authority_renounced: bool = True,
        require_freeze_authority_renounced: bool = True,
        max_danger_risks: int = 0,
        timeout: float = 1.5,
    ) -> None:
        if isinstance(max_score_normalised, bool) or max_score_normalised < 0:
            raise ValueError(f"max_score_normalised must be >= 0, not {max_score_normalised!r}")
        if isinstance(max_raw_score, bool) or max_raw_score < 0:
            raise ValueError(f"max_raw_score must be >= 0, not {max_raw_score!r}")
        if isinstance(max_danger_risks, bool) or max_danger_risks < 0:
            raise ValueError(f"max_danger_risks must be >= 0, not {max_danger_risks!r}")
        if isinstance(timeout, bool) or timeout <= 0:
            raise ValueError(f"timeout must be > 0, not {timeout!r}")
        self.api_base = api_base.rstrip("/")
        self.max_score_normalised = max_score_normalised
        self.max_raw_score = max_raw_score
        self.require_mint_authority_renounced = require_mint_authority_renounced
        self.require_freeze_authority_renounced = require_freeze_authority_renounced
        self.max_danger_risks = max_danger_risks
        self.timeout = timeout

    async def check(self, coin: TokenInfo, ctx: CheckContext) -> str | None:
        url = f"{self.api_base}/tokens/{coin.mint}/report/summary"
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers={"Accept": "application/json"}) as response:
                if response.status != 200:
                    raise CheckUnavailable
                data = await response.json()

        if not isinstance(data, dict):
            raise CheckUnavailable

        score = data.get("score_normalised")
        if score is None:
            score = data.get("score", 0)
        if score > self.max_score_normalised:
            return f"RugCheck score {score} above {self.max_score_normalised}"
        raw_score = data.get("score", 0)
        if raw_score > self.max_raw_score:
            return f"RugCheck raw score {raw_score} above {self.max_raw_score}"

        mint_authority = data.get("mintAuthority")
        if self.require_mint_authority_renounced and mint_authority not in (None, "null"):
            return "mint authority not renounced"

        freeze_authority = data.get("freezeAuthority")
        if self.require_freeze_authority_renounced and freeze_authority not in (None, "null"):
            return "freeze authority not renounced"

        risks = data.get("risks", []) or []
        dangers = [
            risk
            for risk in risks
            if isinstance(risk, dict) and str(risk.get("level", "")).lower() in ("danger", "warn")
        ]
        if len(dangers) > self.max_danger_risks:
            return f"{len(dangers)} rugcheck risks above max {self.max_danger_risks}"

        return None
