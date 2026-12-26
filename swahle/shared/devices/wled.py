"""WLED LED strip via the WLED JSON API."""
from __future__ import annotations

from typing import Any

import httpx


class WledStrip:
    kind = "wled"

    def __init__(self, device_id: str, host: str, *, client: httpx.AsyncClient) -> None:
        self.id = device_id
        self._host = host.rstrip("/")
        self._client = client
        self._options: dict | None = None   # effect/palette names; fixed per firmware

    @property
    def _url(self) -> str:
        return f"http://{self._host}/json/state"

    @staticmethod
    def _color_from_state(state: dict[str, Any]) -> str:
        try:
            rgb = state.get("seg", [{}])[0].get("col", [[255, 255, 255]])[0]
            if len(rgb) >= 3:
                return f"#{int(rgb[0]):02x}{int(rgb[1]):02x}{int(rgb[2]):02x}"
        except Exception:  # noqa: BLE001
            pass
        return "#ffffff"

    async def _get(self) -> dict:
        resp = await self._client.get(self._url, timeout=4.0)
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    async def _post(self, body: dict) -> None:
        resp = await self._client.post(self._url, json=body, timeout=4.0)
        resp.raise_for_status()

    async def state(self) -> dict:
        state = await self._get()
        seg0 = (state.get("seg") or [{}])[0]
        return {
            "device": self.id,
            "on": bool(state.get("on", False)),
            "color": self._color_from_state(state),
            "brightness": int(state.get("bri", 0)),
            "fx": int(seg0.get("fx", 0)),
            "pal": int(seg0.get("pal", 0)),
            "speed": int(seg0.get("sx", 128)),
            "intensity": int(seg0.get("ix", 128)),
        }

    async def options(self) -> dict:
        """Effect and palette names (index = WLED id). Cached: they only
        change with a firmware update."""
        if self._options is None:
            base = f"http://{self._host}/json"
            fx = await self._client.get(f"{base}/effects", timeout=6.0)
            pal = await self._client.get(f"{base}/palettes", timeout=6.0)
            fx.raise_for_status()
            pal.raise_for_status()
            self._options = {"effects": fx.json(), "palettes": pal.json()}
        return self._options

    @staticmethod
    def _int(name: str, value, lo: int, hi: int) -> int:
        try:
            return max(lo, min(hi, int(value)))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be an integer {lo}-{hi}") from exc

    async def toggle(self) -> dict:
        current = await self.state()
        return await self.set(on=not current["on"])

    async def set(self, *, on: bool | None = None, color: str | None = None,
                  brightness: int | None = None, fx: int | None = None,
                  pal: int | None = None, speed: int | None = None,
                  intensity: int | None = None, **_ignored) -> dict:
        # WLED's stored fade is ~0.7s, which makes every tap read as lag; fade
        # app-driven changes over 0.2s instead (one-shot, doesn't touch the
        # device's own setting).
        tt = {"tt": 2}
        seg: dict = {}
        if fx is not None:
            seg["fx"] = self._int("fx", fx, 0, 255)
        if pal is not None:
            seg["pal"] = self._int("pal", pal, 0, 255)
        if speed is not None:
            seg["sx"] = self._int("speed", speed, 0, 255)
        if intensity is not None:
            seg["ix"] = self._int("intensity", intensity, 0, 255)
        if color is not None:
            if not isinstance(color, str) or len(color) != 7 or not color.startswith("#"):
                raise ValueError("color must be in #RRGGBB format")
            try:
                r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            except ValueError as exc:
                raise ValueError("color must be in #RRGGBB format") from exc
            seg["col"] = [[r, g, b]]
            # Picking a plain color means "show this color". Without this a
            # strip left on an effect+palette (e.g. Fire 2012) keeps
            # shimmering and ignores the color entirely.
            if fx is None:
                seg["fx"] = 0
            if pal is None:
                seg["pal"] = 0
        if seg:
            await self._post({**tt, "seg": [seg]})
        if brightness is not None:
            try:
                bri = max(0, min(255, int(brightness)))
            except (TypeError, ValueError) as exc:
                raise ValueError("brightness must be an integer 0-255") from exc
            await self._post({**tt, "bri": bri})
        if on is not None:
            await self._post({**tt, "on": bool(on)})
        return await self.state()

    async def snapshot(self) -> dict:
        """Capture enough state to restore the strip later."""
        st = await self._get()
        seg0 = (st.get("seg") or [{}])[0]
        return {"on": st.get("on"), "bri": st.get("bri"),
                "seg": [{"col": seg0.get("col"), "fx": seg0.get("fx", 0),
                         "sx": seg0.get("sx"), "ix": seg0.get("ix")}]}

    async def restore(self, snap: dict) -> None:
        await self._post(snap)

    async def pulse(self, color: str, fx: int = 2, speed: int = 40) -> None:
        """Run a colored WLED effect (default Breathe) — the strip animates itself."""
        c = color.lstrip("#")
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        await self._post({"on": True, "bri": 200,
                          "seg": [{"col": [[r, g, b]], "fx": fx, "sx": speed}]})

