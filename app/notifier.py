from __future__ import annotations

import asyncio
import json
import smtplib
from email.message import EmailMessage
from typing import Any

import httpx

from app.config import Settings


class Notifier:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.client = httpx.AsyncClient(timeout=30)

    async def close(self) -> None:
        await self.client.aclose()

    def channels(self) -> list[str]:
        out: list[str] = []
        if self.settings.telegram_bot_token and self.settings.telegram_chat_id:
            out.append("telegram")
        if self.settings.alert_webhook_url:
            out.append("webhook")
        if (
            self.settings.smtp_host
            and self.settings.alert_email_from
            and self.settings.alert_email_to
        ):
            out.append("email")
        return out

    async def send(
        self,
        *,
        title: str,
        text: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        results: dict[str, Any] = {}
        tasks = []
        if "telegram" in self.channels():
            tasks.append(("telegram", self._telegram(f"{title}\n\n{text}")))
        if "webhook" in self.channels():
            tasks.append(("webhook", self._webhook(title, text, payload or {})))
        if "email" in self.channels():
            tasks.append(("email", self._email(title, text)))
        for name, task in tasks:
            try:
                await task
                results[name] = {"ok": True}
            except Exception as exc:
                results[name] = {"ok": False, "error": str(exc)[:1000]}
        if not tasks:
            results["dashboard"] = {"ok": True, "note": "No external alert channel configured"}
        return results

    async def _telegram(self, text: str) -> None:
        url = f"https://api.telegram.org/bot{self.settings.telegram_bot_token}/sendMessage"
        # Telegram's message limit is 4096 characters. Keep enough room for a footer.
        chunks = [text[i : i + 3900] for i in range(0, len(text), 3900)] or [text]
        for chunk in chunks:
            response = await self.client.post(
                url,
                json={
                    "chat_id": self.settings.telegram_chat_id,
                    "text": chunk,
                    "disable_web_page_preview": True,
                },
            )
            if response.status_code >= 400:
                raise RuntimeError(
                    f"Telegram HTTP {response.status_code}: {response.text[:1000]}"
                )

    async def _webhook(self, title: str, text: str, payload: dict[str, Any]) -> None:
        response = await self.client.post(
            self.settings.alert_webhook_url,
            json={"title": title, "text": text, "payload": payload},
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"Webhook HTTP {response.status_code}: {response.text[:1000]}"
            )

    async def _email(self, title: str, text: str) -> None:
        def send_sync() -> None:
            message = EmailMessage()
            message["Subject"] = title
            message["From"] = self.settings.alert_email_from
            message["To"] = self.settings.alert_email_to
            message.set_content(text)
            with smtplib.SMTP(self.settings.smtp_host, self.settings.smtp_port, timeout=30) as server:
                if self.settings.smtp_use_tls:
                    server.starttls()
                if self.settings.smtp_username:
                    server.login(self.settings.smtp_username, self.settings.smtp_password)
                server.send_message(message)

        await asyncio.to_thread(send_sync)


def format_signal_digest(
    *,
    signal_name: str,
    trade_date: str,
    cutoff_local: str,
    rows: list[dict[str, Any]],
    total_matches: int,
    dashboard_url: str,
    coverage_note: str | None = None,
) -> str:
    lines = [
        signal_name,
        f"Date: {trade_date}",
        f"Decision cutoff: {cutoff_local}",
        f"Trigger matches: {total_matches}",
    ]
    if coverage_note:
        lines.append(f"Coverage: {coverage_note}")
    lines.append("")
    if not rows:
        lines.append("No trade-grade stocks passed the probability, expected-return, liquidity and downside gates.")
    else:
        for index, row in enumerate(rows, 1):
            symbol = row.get("symbol")
            probability = row.get("probability")
            lower = row.get("lower_bound")
            expected = row.get("expected_net_return_pct")
            confidence = row.get("confidence_grade") or "—"
            price = row.get("price")
            parts = [f"{index}. {symbol}"]
            if probability is not None:
                parts.append(f"P(+3% net) {float(probability)*100:.1f}%")
            if lower is not None:
                parts.append(f"lower {float(lower)*100:.1f}%")
            if expected is not None:
                parts.append(f"EV {float(expected):+.2f}%")
            parts.append(f"confidence {confidence}")
            if price:
                parts.append(f"${float(price):,.4f}")
            lines.append(" — ".join(parts))
    if dashboard_url:
        lines.extend(["", f"Dashboard: {dashboard_url}"])
    lines.extend([
        "",
        "Research alert only. No order was placed. All independently qualifying stocks are retained; there is no daily stock-count cap.",
    ])
    return "\n".join(lines)
