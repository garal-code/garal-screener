# Evolución diaria de la cartera (valor y rentabilidad TWR)

Daily portfolio evolution: a new garal-screener endpoint `GET /api/v1/carteras/{cartera_id}/evolucion` computed on the fly with yfinance, and one dashboard chart in investment-portfolio-ui with a toggle between value, cumulative return and daily return.
Repos: garal-screener (branch feat/evolucion-cartera from origin/develop, worktree ../garal-screener-evolucion) and investment-portfolio-ui (branch feat/evolucion-cartera from origin/main, worktree ../investment-portfolio-ui-evolucion). Identical copy of this document in both.

## Specs

S1. User intent (L1): "quiero generar unas graficas de mi cartera. Creo que quiero algo com las rentabilidades de la cartera de cada dia y tambien el valor en si."

S2. Return method: time-weighted return (TWR), chosen by the user ("B: TWR, descuenta lo que metes o sacas"). Example the user accepted: 100 € invested, a flat market day, 50 € deposited, closing value 150 € → simple change would be +50 %, TWR is `(150 − 50) / 100 − 1 = 0 %`.

S3. Data computed on the fly with yfinance ("Al vuelo con yfinance"): no new table, no migration, no cron.

S4. Endpoint `GET /api/v1/carteras/{cartera_id}/evolucion?periodo=<p>` in `app/routers/posiciones.py`, guarded by `get_owned_cartera` (404 for a missing or foreign cartera).
- `periodo` optional; allowed values `calculos.PERIODOS_VALIDOS`; any other value → 400 as `/rentabilidad` does. Omitted = "total": from the date of the cartera's first movimiento.
- Cartera without movimientos → 200 with `puntos: []`.
- Total price provider failure (`ProveedorPreciosError`) → 503 as `/analisis` does.

S5. Response schema (`app/schemas.py`):
```
PuntoEvolucion { fecha: date, valor_eur: float, flujo_neto_eur: float,
                 rentabilidad_diaria_pct: float, rentabilidad_acumulada_pct: float }
EvolucionCartera { cartera_id: int, periodo: str | null, fecha_inicio: date, fecha_fin: date,
                   puntos: list[PuntoEvolucion], tickers_sin_dato: list[str] }
```
`*_pct` are percentages with the same convention as `RentabilidadCartera.rentabilidad_pct` (e.g. −0.24 means −0.24 %). `valor_eur` and `flujo_neto_eur` rounded to 2 decimals. Points ordered by `fecha` ascending.

S6. Calculations (explained to and accepted by the user):
1. Value of the day: `sum over held instruments of quantity held at end of day × unadjusted close / fx`. Example: 10 Apple × 200 $ / 1.10 = 1,818 €; 50 Santander × 4 € / 1 = 200 €; value = 2,018 €.
2. Net flow of the day, in EUR: buy `+ (quantity × price / fx + commission)`, sell `− (quantity × price / fx − commission)`; fx = the movimiento's `tipo_cambio`, or the daily FX of that date when missing; EUR instruments use 1. Example: buy 2 Apple at 198 $, fx 1.10, commission 1 € → +361 €; sell 10 Santander at 4 €, commission 1 € → −39 €; net flow +322 €.
3. Daily return: `(value today − value yesterday − flow today) / (value yesterday + inflow today)`, where inflow = the positive part of the net flow (buys count from the start of the day, sells until its end). Example: yesterday 1,700 €, today 2,018 €, flow +322 € → `−4 / 2,022 = −0.20 %`. (Original L5 formula `(value today − flow today) / value yesterday − 1` gave −0.24 % here, but < −100 % for large buys; see L10.)
4. Cumulative return: `(1 + r1) × (1 + r2) × … − 1`.

S7. Series rules:
- Prices: one batched `yf.download(interval="1d", auto_adjust=False)` for all tickers, using unadjusted `Close` (adjusted prices would falsify past values); daily FX the same way with the existing pair convention `EUR{MONEDA}=X` (USD per 1 EUR). Model the new fetchers on `obtener_precios_mensuales_batch` / `_fetch_precios_mensuales`, which stay unchanged (Markowitz uses them).
- Dates: the union of trading dates of the downloaded tickers inside the range; a ticker without a close on a date carries its last close forward (same for FX).
- Base point: the first point is the last trading date on or before `fecha_inicio`; leading points without positions (value 0) are dropped, so "total" starts on the first trading date with positions. The first point has `rentabilidad_diaria_pct = 0` and `rentabilidad_acumulada_pct = 0`. Download from `fecha_inicio − 7 days` to find it. Movimientos before the first downloaded trading date are pre-existing holdings, never flow.
- Flows of movimientos dated on a non-trading day are added to the next point.
- When value yesterday ≤ 0 (no positions held), the daily return is 0.
- A failed daily FX download is not a 503: instruments in those currencies are excluded like below.
- Instruments without ticker, without any close, or whose currency has no FX are excluded from value and flows and listed in `tickers_sin_dato` (`ticker or isin`), as `/resumen` does; a missing FX is never assumed to be 1.

S8. Frontend: one chart with a toggle, not several lines in one chart. User: "no quiero varia linea en la misma grafica sino un boton para cambiar de una a otra". Views:
- "Valor": line of `valor_eur` per day. User: "valor tiene la cartera es decir ayer era 100 hoy 99 mañan 110. Asi se va formando la grafica."
- "Rentabilidad acumulada": line of `rentabilidad_acumulada_pct`.
- "Rentabilidad diaria": bars of `rentabilidad_diaria_pct`, gain colour for ≥ 0 and loss colour (plum) for < 0, reusing the colours ValueBlock uses.

S9. Frontend integration: a card "Evolución" on the dashboard between ValueBlock and CompositionCard; it follows the dashboard's selected period (`PeriodoSeleccionado`; 'total' sends no `periodo`). Default view "Valor". Loading, error and empty states; when `tickers_sin_dato` is not empty, a short note naming them. Money respects the privacy preference exactly as ValueBlock does. UI copy in Spain Spanish (tú). `['evolucion', carteraId]` is invalidated wherever `['rentabilidad', carteraId]` is, and also when a movimiento is created or deleted and (`['evolucion']`) when an instrument is updated.

## Tasks

T1 [S2-S7] garal-screener: fetchers, `app/services/evolucion.py` (`calcular_evolucion_cartera`), schemas, endpoint, tests — route: inline (parent) — commit: pending
T2 [S5, S8-S9] investment-portfolio-ui: type, `portfolio.evolucion`, `useEvolucion`, `EvolucionCard` + charts, invalidation, tests — route: gentle-ai-worker in ../investment-portfolio-ui-evolucion (against the S5 contract with MSW) — commit: 79f1dce

## Log

L1 (user, original request): "quiero generar unas graficas de mi cartera. Creo que quiero algo com las rentabilidades de la cartera de cada dia y tambien el valor en si. No se si esto tambien obliga a modifciar algo en el screener"
L2 (user decisions in the first session): data "Al vuelo con yfinance (Recomendado)"; charts "Rentabilidad acumulada %, Rentabilidad diaria %".
L3 (user): method "B: TWR, descuenta lo que metes o sacas (Recomendado)".
L4 (user): "noo a este me referia a que valor tiene la cartera es decir ayer era 100 hoy 99 mañan 110. Asi se va formando la grafica. Ademas no quiero varia linea en la misma grafica sino un boton para cambiar de una a otra"
L5 (user): approved the plan and the S6 calculations: "Sí, empieza".
L6 (evidence): garal-screener baseline on origin/develop 660711f: `make check` 369 passed, coverage 91.97 %. The main garal-screener worktree has an unrelated uncommitted change in app/schemas.py on fix/created-at-default, left untouched.
L7 (evidence, T1): garal-screener feat/evolucion-cartera: `make check` (ruff, format, mypy, pytest) green, 393 passed, coverage 92.47 %, app/services/evolucion.py 100 %. Decisions made inline and written into S7: leading zero-value points dropped; FX download failure excludes instruments instead of 503.
L8 (evidence, T2 follow-up): worker reported useCrearMovimiento/useEliminarMovimiento did not invalidate the chart (pre-existing gap for rentabilidad too); the parent added `['evolucion', …]` invalidation there and in useActualizarInstrumento (RED 3 failing → GREEN); `npm test` 398 passed, `tsc --noEmit` clean. No lint script exists in the repo.
L9 (evidence, integration): headless Playwright against the real T1 endpoint (screener worktree on a /tmp copy of the local DB, Next dev --webpack on localhost:3010, "Cartera de pruebas"): GET /carteras/13/evolucion?periodo=ytd 200; the three views render (Valor ends at ~51.1k EUR, matching the header; Rentabilidad acumulada ~+20 %; daily bars green/plum). Only console error: the expected pre-login 401 on /auth/me. Note: the YTD TWR (~+20 %) and the header % (+20,56 %, cost-basis method) are different measures.
L10 (user, 2026-12-24): "revisa la rentabilidad acumulada por que para el usuario pepe1@gmail.com, me sale una rentabilñidad acumulada del -500% aprox". Diagnosed on Railway develop (cartera 1): on 2026-02-02 a 19,434 € buy (IWDA at 158 vs close ~110) against 1,326 € held gave daily −410.9 % with the end-of-day flow formula; cumulative −601.8 %. Fix: inflows count from the start of the day (S6 item 3 rewritten); that day becomes −26.2 %. Branch fix/evolucion-compras-grandes.
