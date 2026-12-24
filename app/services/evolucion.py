"""
Evolución diaria de una cartera: valor en EUR y rentabilidad ponderada por
tiempo (TWR).

La rentabilidad de cada día descuenta el dinero que entra o sale por compras y
ventas, para que una aportación no parezca una ganancia:

    rentabilidad diaria = (valor hoy − valor ayer − flujo neto hoy) / (valor ayer + entrada hoy)
    rentabilidad acumulada = (1 + r1) × (1 + r2) × … − 1

El dinero que entra (compras) cuenta desde el inicio del día y el que sale
(ventas) hasta el final: así una compra grande frente a lo que ya había nunca
da una rentabilidad por debajo del −100 % (con el flujo al final del día, pagar
una compra por encima del cierre se medía contra el valor de ayer).

Cálculo puro sobre movimientos y series ya descargadas: no consulta la base de
datos ni el proveedor de precios.
"""

from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from app.models import Instrumento, Movimiento

SerieDiaria = list[tuple[date, float]]


@dataclass(frozen=True)
class PuntoEvolucionCalculado:
    fecha: date
    valor_eur: float
    flujo_neto_eur: float
    rentabilidad_diaria_pct: float
    rentabilidad_acumulada_pct: float


@dataclass(frozen=True)
class EvolucionCalculada:
    puntos: list[PuntoEvolucionCalculado]
    # `ticker or isin` de los instrumentos excluidos por falta de datos
    tickers_sin_dato: list[str]


class _SerieConArrastre:
    """Serie diaria que, en una fecha sin dato, devuelve el último anterior."""

    def __init__(self, serie: SerieDiaria):
        ordenada = sorted(serie)
        self._fechas = [fecha for fecha, _ in ordenada]
        self._valores = [valor for _, valor in ordenada]

    def valor_en(self, fecha: date) -> float | None:
        posicion = bisect_right(self._fechas, fecha)
        return self._valores[posicion - 1] if posicion else None


_TIPO_CAMBIO_EUR = _SerieConArrastre([(date.min, 1.0)])


def _es_eur(instrumento: Instrumento) -> bool:
    return (instrumento.moneda or "EUR").upper() == "EUR"


def _etiqueta(instrumento: Instrumento) -> str:
    return instrumento.ticker or instrumento.isin


@dataclass(frozen=True)
class _SeriesDeInstrumento:
    cierre: _SerieConArrastre
    tipo_cambio: _SerieConArrastre


@dataclass(frozen=True)
class _ValorYFlujoDelDia:
    fecha: date
    valor_eur: float
    flujo_neto_eur: float


def calcular_evolucion_cartera(
    movimientos: Sequence[Movimiento],
    cierres_por_ticker: dict[str, SerieDiaria],
    tipo_cambio_por_moneda: dict[str, SerieDiaria],
    fecha_inicio: date,
    fecha_fin: date,
) -> EvolucionCalculada:
    """
    Calcula un punto por día con cotización entre `fecha_inicio` y `fecha_fin`.

    - El primer punto es el último día con cotización en o antes de
      `fecha_inicio` y tiene rentabilidad 0; los puntos iniciales sin
      posiciones (valor 0) se descartan.
    - Un ticker sin cierre un día arrastra su último cierre (igual el FX).
    - Los flujos de movimientos en días sin cotización van al siguiente punto.
    - Los instrumentos sin ticker, sin cierres o sin tipo de cambio se excluyen
      del valor y de los flujos y se listan en `tickers_sin_dato`; nunca se
      supone un tipo de cambio de 1.
    """
    movimientos_ordenados = sorted(movimientos, key=lambda movimiento: movimiento.fecha)
    series_por_isin, tickers_sin_dato = _separar_instrumentos_con_datos(
        movimientos_ordenados, cierres_por_ticker, tipo_cambio_por_moneda
    )
    movimientos_incluidos = [m for m in movimientos_ordenados if m.instrumento.isin in series_por_isin]
    fechas_con_cotizacion = sorted(
        {
            fecha
            for movimiento in movimientos_incluidos
            for fecha, _ in cierres_por_ticker[str(movimiento.instrumento.ticker)]
            if fecha <= fecha_fin
        }
    )
    if not fechas_con_cotizacion:
        return EvolucionCalculada(puntos=[], tickers_sin_dato=tickers_sin_dato)

    dias = _calcular_valores_y_flujos(movimientos_incluidos, series_por_isin, fechas_con_cotizacion)
    # Punto base: último día con cotización en o antes del inicio
    dias = dias[max(bisect_right(fechas_con_cotizacion, fecha_inicio) - 1, 0) :]
    while dias and round(dias[0].valor_eur, 2) == 0:
        dias.pop(0)
    return EvolucionCalculada(puntos=_calcular_rentabilidades(dias), tickers_sin_dato=tickers_sin_dato)


def _separar_instrumentos_con_datos(
    movimientos: list[Movimiento],
    cierres_por_ticker: dict[str, SerieDiaria],
    tipo_cambio_por_moneda: dict[str, SerieDiaria],
) -> tuple[dict[str, _SeriesDeInstrumento], list[str]]:
    """Series de los instrumentos con cierres y tipo de cambio, y etiquetas del resto."""
    series_por_isin: dict[str, _SeriesDeInstrumento] = {}
    tickers_sin_dato: list[str] = []
    for movimiento in movimientos:
        instrumento = movimiento.instrumento
        if instrumento.isin in series_por_isin or _etiqueta(instrumento) in tickers_sin_dato:
            continue
        cierres = cierres_por_ticker.get(instrumento.ticker or "")
        tipos_cambio = None if _es_eur(instrumento) else tipo_cambio_por_moneda.get((instrumento.moneda or "").upper())
        if cierres and (_es_eur(instrumento) or tipos_cambio):
            series_por_isin[instrumento.isin] = _SeriesDeInstrumento(
                cierre=_SerieConArrastre(cierres),
                tipo_cambio=_SerieConArrastre(tipos_cambio) if tipos_cambio else _TIPO_CAMBIO_EUR,
            )
        else:
            tickers_sin_dato.append(_etiqueta(instrumento))
    return series_por_isin, tickers_sin_dato


def _flujo_eur(movimiento: Movimiento, serie_tipo_cambio: _SerieConArrastre, fecha_punto: date) -> float:
    """Compra: +(importe + comisión). Venta: −(importe − comisión). En EUR."""
    tipo_cambio = (
        movimiento.tipo_cambio or serie_tipo_cambio.valor_en(movimiento.fecha) or serie_tipo_cambio.valor_en(fecha_punto)
    )
    importe_eur = movimiento.cantidad * movimiento.precio / tipo_cambio if tipo_cambio else 0.0
    comision = movimiento.comision or 0.0
    return importe_eur + comision if movimiento.tipo == "compra" else -(importe_eur - comision)


def _calcular_valores_y_flujos(
    movimientos: list[Movimiento],
    series_por_isin: dict[str, _SeriesDeInstrumento],
    fechas_con_cotizacion: list[date],
) -> list[_ValorYFlujoDelDia]:
    """Valor al cierre y flujo neto de cada día con cotización."""
    cantidad_por_isin: dict[str, float] = {}
    siguiente_movimiento = 0
    dias: list[_ValorYFlujoDelDia] = []
    # Lo anterior al primer día con cotización son posiciones previas, no flujo
    fecha_anterior = fechas_con_cotizacion[0] - timedelta(days=1)
    for fecha in fechas_con_cotizacion:
        flujo_neto = 0.0
        while siguiente_movimiento < len(movimientos) and movimientos[siguiente_movimiento].fecha <= fecha:
            movimiento = movimientos[siguiente_movimiento]
            isin = movimiento.instrumento.isin
            signo = 1 if movimiento.tipo == "compra" else -1
            cantidad_por_isin[isin] = cantidad_por_isin.get(isin, 0.0) + signo * movimiento.cantidad
            if movimiento.fecha > fecha_anterior:
                flujo_neto += _flujo_eur(movimiento, series_por_isin[isin].tipo_cambio, fecha)
            siguiente_movimiento += 1
        fecha_anterior = fecha
        valor = sum(
            cantidad * cierre / tipo_cambio
            for isin, cantidad in cantidad_por_isin.items()
            if (cierre := series_por_isin[isin].cierre.valor_en(fecha)) is not None
            and (tipo_cambio := series_por_isin[isin].tipo_cambio.valor_en(fecha))
        )
        dias.append(_ValorYFlujoDelDia(fecha=fecha, valor_eur=valor, flujo_neto_eur=flujo_neto))
    return dias


def _calcular_rentabilidades(dias: list[_ValorYFlujoDelDia]) -> list[PuntoEvolucionCalculado]:
    """TWR: diaria = (valor − valor de ayer − flujo) / (valor de ayer + entrada); acumulada encadenada."""
    puntos: list[PuntoEvolucionCalculado] = []
    factor_acumulado = 1.0
    valor_ayer: float | None = None
    for dia in dias:
        rentabilidad_diaria = 0.0
        if valor_ayer is not None:
            capital_invertido = valor_ayer + max(dia.flujo_neto_eur, 0.0)
            if round(capital_invertido, 2) > 0:
                rentabilidad_diaria = (dia.valor_eur - valor_ayer - dia.flujo_neto_eur) / capital_invertido
        factor_acumulado *= 1 + rentabilidad_diaria
        puntos.append(
            PuntoEvolucionCalculado(
                fecha=dia.fecha,
                valor_eur=round(dia.valor_eur, 2),
                flujo_neto_eur=round(dia.flujo_neto_eur, 2),
                rentabilidad_diaria_pct=round(rentabilidad_diaria * 100, 4),
                rentabilidad_acumulada_pct=round((factor_acumulado - 1) * 100, 4),
            )
        )
        valor_ayer = dia.valor_eur
    return puntos
