"""
Tests de la evolución diaria de la cartera (valor y rentabilidad TWR).

Spec: odd/tasks/evolucion-cartera.md (S4-S7).
"""

from contextlib import contextmanager
from datetime import date
from unittest.mock import AsyncMock, patch

import pytest

from app import models
from app.services.evolucion import calcular_evolucion_cartera
from app.services.precios import ProveedorPreciosError

BASE = "/api/v1"

APPLE = models.Instrumento(isin="US0378331005", ticker="AAPL", moneda="USD")
SANTANDER = models.Instrumento(isin="ES0113900J37", ticker="SAN.MC", moneda="EUR")


def _movimiento(instrumento, tipo, fecha, cantidad, precio, comision=0.0, tipo_cambio=None):
    return models.Movimiento(
        instrumento=instrumento,
        tipo=tipo,
        fecha=fecha,
        cantidad=cantidad,
        precio=precio,
        comision=comision,
        tipo_cambio=tipo_cambio,
    )


def _puntos_como_tuplas(resultado):
    return [
        (
            punto.fecha,
            punto.valor_eur,
            punto.flujo_neto_eur,
            punto.rentabilidad_diaria_pct,
            punto.rentabilidad_acumulada_pct,
        )
        for punto in resultado.puntos
    ]


# Semana de ejemplo: lunes 1 a jueves 4 de abril de 2024
LUNES, MARTES, MIERCOLES, JUEVES = (date(2024, 4, dia) for dia in (1, 2, 3, 4))


class TestCalcularEvolucionCartera:
    def test_aportacion_en_dia_plano_rinde_cero(self):
        # S2: 100 € invertidos, día plano, metes 50 € → valor 150 €, TWR 0 %
        movimientos = [
            _movimiento(SANTANDER, "compra", LUNES, 25, 4.0),
            _movimiento(SANTANDER, "compra", MARTES, 12.5, 4.0),
        ]
        cierres = {"SAN.MC": [(LUNES, 4.0), (MARTES, 4.0)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, LUNES, MARTES)

        assert _puntos_como_tuplas(resultado) == [
            (LUNES, 100.0, 100.0, 0.0, 0.0),
            (MARTES, 150.0, 50.0, 0.0, 0.0),
        ]
        assert resultado.tickers_sin_dato == []

    def test_ejemplo_de_los_tres_calculos(self):
        # S6: las entradas cuentan desde el inicio del día → (hoy − ayer − flujo) / (ayer + flujo)
        movimientos = [
            _movimiento(APPLE, "compra", LUNES, 8, 210.0, tipo_cambio=1.20),
            _movimiento(SANTANDER, "compra", LUNES, 60, 4.0),
            _movimiento(APPLE, "compra", MARTES, 2, 198.0, comision=1.0, tipo_cambio=1.10),
            _movimiento(SANTANDER, "venta", MARTES, 10, 4.0, comision=1.0),
        ]
        cierres = {"AAPL": [(LUNES, 181.5), (MARTES, 200.0)], "SAN.MC": [(LUNES, 4.0), (MARTES, 4.0)]}
        fx_por_moneda = {"USD": [(LUNES, 1.10), (MARTES, 1.10)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, fx_por_moneda, LUNES, MARTES)

        lunes, martes = resultado.puntos
        # 8 × 181,5 / 1,10 + 60 × 4 = 1.320 + 240
        assert lunes.valor_eur == pytest.approx(1560.0)
        # 10 × 200 / 1,10 + 50 × 4 = 1.818,18 + 200
        assert martes.valor_eur == pytest.approx(2018.18)
        # +(2 × 198 / 1,10 + 1) − (10 × 4 − 1) = 361 − 39
        assert martes.flujo_neto_eur == pytest.approx(322.0)
        # (2.018,18 − 1.560 − 322) / (1.560 + 322)
        assert martes.rentabilidad_diaria_pct == pytest.approx((2018.1818 - 1560 - 322) / (1560 + 322) * 100, abs=1e-3)

    def test_semana_con_compra_y_venta_encadena_la_acumulada(self):
        # Semana con una compra y una venta: la compra del martes al cierre diluye su +1 %
        movimientos = [
            _movimiento(SANTANDER, "compra", LUNES, 1000, 10.0),
            _movimiento(SANTANDER, "compra", MARTES, 99.00990099, 10.1),
            _movimiento(SANTANDER, "venta", MIERCOLES, 202.06143, 9.898),
        ]
        cierres = {"SAN.MC": [(LUNES, 10.0), (MARTES, 10.1), (MIERCOLES, 9.898), (JUEVES, 9.99698)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, LUNES, JUEVES)

        diarias = [punto.rentabilidad_diaria_pct for punto in resultado.puntos]
        martes = 100 / 11000  # (11.100 − 10.000 − 1.000) / (10.000 + 1.000)
        assert diarias == pytest.approx([0.0, martes * 100, -2.0, 1.0], abs=1e-3)
        acumulada = resultado.puntos[-1].rentabilidad_acumulada_pct
        assert acumulada == pytest.approx(((1 + martes) * 0.98 * 1.01 - 1) * 100, abs=1e-3)

    def test_compra_grande_frente_a_la_cartera_nunca_baja_del_menos_100(self):
        # Caso real (pepe1 en develop): 100 € en cartera y una compra de 1.200 €
        # pagada por encima del cierre. Con el flujo al final del día salía −200 %.
        movimientos = [
            _movimiento(SANTANDER, "compra", LUNES, 10, 10.0),
            _movimiento(SANTANDER, "compra", MARTES, 100, 12.0),
        ]
        cierres = {"SAN.MC": [(LUNES, 10.0), (MARTES, 10.0)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, LUNES, MARTES)

        martes = resultado.puntos[-1]
        # (1.100 − 100 − 1.200) / (100 + 1.200)
        assert martes.rentabilidad_diaria_pct == pytest.approx(-200 / 1300 * 100, abs=1e-3)
        assert martes.rentabilidad_acumulada_pct == pytest.approx(-200 / 1300 * 100, abs=1e-3)

    def test_recompra_tras_venderlo_todo_cuenta_desde_el_precio_de_compra(self):
        movimientos = [
            _movimiento(SANTANDER, "compra", LUNES, 100, 10.0),
            _movimiento(SANTANDER, "venta", MARTES, 100, 10.0),
            _movimiento(SANTANDER, "compra", MIERCOLES, 100, 10.0),
        ]
        cierres = {"SAN.MC": [(LUNES, 10.0), (MARTES, 10.0), (MIERCOLES, 11.0)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, LUNES, MIERCOLES)

        # (1.100 − 0 − 1.000) / (0 + 1.000)
        assert resultado.puntos[-1].rentabilidad_diaria_pct == pytest.approx(10.0)

    def test_valor_usa_el_fx_del_dia_y_flujo_sin_tipo_cambio_usa_el_fx_historico(self):
        movimientos = [_movimiento(APPLE, "compra", MARTES, 10, 110.0)]
        cierres = {"AAPL": [(LUNES, 100.0), (MARTES, 110.0)]}
        fx_por_moneda = {"USD": [(LUNES, 1.0), (MARTES, 1.10)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, fx_por_moneda, LUNES, MARTES)

        # El lunes no había posiciones: se descarta como punto inicial vacío
        assert _puntos_como_tuplas(resultado) == [(MARTES, 1000.0, 1000.0, 0.0, 0.0)]

    def test_punto_base_es_el_ultimo_dia_con_cotizacion_anterior_al_inicio(self):
        # Inicio en sábado: la base es el viernes y el lunes ya cuenta su variación
        viernes, sabado, lunes = date(2024, 3, 29), date(2024, 3, 30), LUNES
        movimientos = [_movimiento(SANTANDER, "compra", date(2024, 3, 1), 100, 10.0)]
        cierres = {"SAN.MC": [(date(2024, 3, 28), 9.0), (viernes, 10.0), (lunes, 10.5)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, sabado, lunes)

        assert _puntos_como_tuplas(resultado) == [
            (viernes, 1000.0, 0.0, 0.0, 0.0),
            (lunes, 1050.0, 0.0, 5.0, 5.0),
        ]

    def test_flujo_en_dia_sin_cotizacion_se_suma_al_siguiente_punto(self):
        sabado = date(2024, 3, 30)
        movimientos = [
            _movimiento(SANTANDER, "compra", date(2024, 3, 29), 100, 10.0),
            _movimiento(SANTANDER, "compra", sabado, 10, 10.0),
        ]
        cierres = {"SAN.MC": [(date(2024, 3, 29), 10.0), (LUNES, 10.0)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, date(2024, 3, 29), LUNES)

        assert _puntos_como_tuplas(resultado)[-1] == (LUNES, 1100.0, 100.0, 0.0, 0.0)

    def test_dia_sin_cierre_de_un_ticker_arrastra_su_ultimo_cierre(self):
        movimientos = [
            _movimiento(SANTANDER, "compra", LUNES, 100, 10.0),
            _movimiento(APPLE, "compra", LUNES, 10, 100.0, tipo_cambio=1.0),
        ]
        # Martes festivo en Madrid: SAN.MC no cotiza, AAPL sí
        cierres = {"SAN.MC": [(LUNES, 10.0), (MIERCOLES, 11.0)], "AAPL": [(LUNES, 100.0), (MARTES, 100.0), (MIERCOLES, 100.0)]}
        fx_por_moneda = {"USD": [(LUNES, 1.0)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, fx_por_moneda, LUNES, MIERCOLES)

        assert [(punto.fecha, punto.valor_eur) for punto in resultado.puntos] == [
            (LUNES, 2000.0),
            (MARTES, 2000.0),
            (MIERCOLES, 2100.0),
        ]

    def test_cartera_vendida_entera_rinde_cero_mientras_no_hay_posiciones(self):
        movimientos = [
            _movimiento(SANTANDER, "compra", LUNES, 100, 10.0),
            _movimiento(SANTANDER, "venta", MARTES, 100, 10.0),
        ]
        cierres = {"SAN.MC": [(LUNES, 10.0), (MARTES, 10.0), (MIERCOLES, 12.0)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, LUNES, MIERCOLES)

        assert _puntos_como_tuplas(resultado) == [
            (LUNES, 1000.0, 1000.0, 0.0, 0.0),
            (MARTES, 0.0, -1000.0, 0.0, 0.0),
            (MIERCOLES, 0.0, 0.0, 0.0, 0.0),
        ]

    def test_instrumentos_sin_ticker_sin_cierres_o_sin_fx_se_excluyen(self):
        sin_ticker = models.Instrumento(isin="XX0000000001", ticker=None, moneda="EUR")
        sin_cierres = models.Instrumento(isin="XX0000000002", ticker="NODATA", moneda="EUR")
        sin_fx = models.Instrumento(isin="XX0000000003", ticker="7203.T", moneda="JPY")
        movimientos = [
            _movimiento(SANTANDER, "compra", LUNES, 100, 10.0),
            _movimiento(sin_ticker, "compra", LUNES, 1, 500.0),
            _movimiento(sin_cierres, "compra", LUNES, 1, 500.0),
            _movimiento(sin_fx, "compra", LUNES, 1, 500.0, tipo_cambio=160.0),
        ]
        cierres = {"SAN.MC": [(LUNES, 10.0)], "7203.T": [(LUNES, 3000.0)]}

        resultado = calcular_evolucion_cartera(movimientos, cierres, {}, LUNES, LUNES)

        assert _puntos_como_tuplas(resultado) == [(LUNES, 1000.0, 1000.0, 0.0, 0.0)]
        assert resultado.tickers_sin_dato == ["XX0000000001", "NODATA", "7203.T"]

    def test_sin_cierres_no_hay_puntos(self):
        movimientos = [_movimiento(SANTANDER, "compra", LUNES, 100, 10.0)]

        resultado = calcular_evolucion_cartera(movimientos, {}, {}, LUNES, MARTES)

        assert resultado.puntos == []
        assert resultado.tickers_sin_dato == ["SAN.MC"]


def _crear_cartera_con_compra(auth_client, db_session, fecha=date(2024, 4, 1)):
    cartera_id = auth_client.post(f"{BASE}/carteras", json={"nombre": "Test"}).json()["id"]
    instrumento = models.Instrumento(isin="ES0113900J37", ticker="SAN.MC", moneda="EUR")
    db_session.add(instrumento)
    db_session.flush()
    db_session.add(
        models.Movimiento(
            cartera_id=cartera_id,
            instrumento_id=instrumento.id,
            tipo="compra",
            fecha=fecha,
            cantidad=100,
            precio=10.0,
            comision=0.0,
        )
    )
    db_session.commit()
    return cartera_id


@contextmanager
def _mock_series(cierres=None, fx_por_moneda=None, error=None):
    mocks = {
        "obtener_precios_diarios_batch": AsyncMock(return_value=cierres or {}, side_effect=error),
        "obtener_fx_diario_batch": AsyncMock(return_value=fx_por_moneda or {}),
    }
    with patch.multiple("app.routers.posiciones.precios", **mocks):
        yield mocks


class TestEvolucionEndpoint:
    def test_total_empieza_en_el_primer_movimiento(self, auth_client, db_session):
        cartera_id = _crear_cartera_con_compra(auth_client, db_session)
        cierres = {"SAN.MC": [(date(2024, 3, 28), 9.0), (LUNES, 10.0), (MARTES, 11.0)]}
        with _mock_series(cierres=cierres) as mocks:
            r = auth_client.get(f"{BASE}/carteras/{cartera_id}/evolucion")

        assert r.status_code == 200
        data = r.json()
        assert data["cartera_id"] == cartera_id
        assert data["periodo"] is None
        assert data["fecha_inicio"] == "2024-04-01"
        assert data["tickers_sin_dato"] == []
        assert data["puntos"] == [
            {
                "fecha": "2024-04-01",
                "valor_eur": 1000.0,
                "flujo_neto_eur": 1000.0,
                "rentabilidad_diaria_pct": 0.0,
                "rentabilidad_acumulada_pct": 0.0,
            },
            {
                "fecha": "2024-04-02",
                "valor_eur": 1100.0,
                "flujo_neto_eur": 0.0,
                "rentabilidad_diaria_pct": 10.0,
                "rentabilidad_acumulada_pct": 10.0,
            },
        ]
        # Descarga desde una semana antes del inicio para encontrar el punto base
        args = mocks["obtener_precios_diarios_batch"].call_args.args
        assert args[0] == ["SAN.MC"]
        assert args[1] == date(2024, 3, 25)

    def test_periodo_valido_se_devuelve_y_fija_el_inicio(self, auth_client, db_session):
        cartera_id = _crear_cartera_con_compra(auth_client, db_session, fecha=date(2020, 1, 2))
        with _mock_series(cierres={"SAN.MC": [(date.today(), 10.0)]}):
            r = auth_client.get(f"{BASE}/carteras/{cartera_id}/evolucion", params={"periodo": "ytd"})

        assert r.status_code == 200
        data = r.json()
        assert data["periodo"] == "ytd"
        assert data["fecha_inicio"] == date(date.today().year, 1, 1).isoformat()
        assert data["fecha_fin"] == date.today().isoformat()

    def test_periodo_invalido_devuelve_400(self, auth_client, db_session):
        cartera_id = _crear_cartera_con_compra(auth_client, db_session)
        with _mock_series():
            r = auth_client.get(f"{BASE}/carteras/{cartera_id}/evolucion", params={"periodo": "5y"})
        assert r.status_code == 400
        assert "periodo inválido" in r.json()["detail"]

    def test_cartera_sin_movimientos_devuelve_lista_vacia(self, auth_client):
        cartera_id = auth_client.post(f"{BASE}/carteras", json={"nombre": "Vacía"}).json()["id"]
        with _mock_series() as mocks:
            r = auth_client.get(f"{BASE}/carteras/{cartera_id}/evolucion")
        assert r.status_code == 200
        assert r.json()["puntos"] == []
        assert r.json()["tickers_sin_dato"] == []
        mocks["obtener_precios_diarios_batch"].assert_not_called()

    def test_fallo_del_proveedor_devuelve_503(self, auth_client, db_session):
        cartera_id = _crear_cartera_con_compra(auth_client, db_session)
        with _mock_series(error=ProveedorPreciosError("caído")):
            r = auth_client.get(f"{BASE}/carteras/{cartera_id}/evolucion")
        assert r.status_code == 503

    def test_cartera_ajena_devuelve_404(self, auth_client, second_auth_client, db_session):
        cartera_id = _crear_cartera_con_compra(auth_client, db_session)
        with _mock_series():
            r = second_auth_client.get(f"{BASE}/carteras/{cartera_id}/evolucion")
        assert r.status_code == 404

    def test_fallo_del_fx_excluye_los_instrumentos_sin_tipo_de_cambio(self, auth_client, db_session):
        cartera_id = _crear_cartera_con_compra(auth_client, db_session)
        apple = models.Instrumento(isin="US0378331005", ticker="AAPL", moneda="USD")
        db_session.add(apple)
        db_session.flush()
        db_session.add(
            models.Movimiento(
                cartera_id=cartera_id, instrumento_id=apple.id, tipo="compra", fecha=LUNES, cantidad=1, precio=100.0
            )
        )
        db_session.commit()
        cierres = {"SAN.MC": [(LUNES, 10.0)], "AAPL": [(LUNES, 100.0)]}
        with _mock_series(cierres=cierres) as mocks:
            mocks["obtener_fx_diario_batch"].side_effect = ProveedorPreciosError("sin fx")
            r = auth_client.get(f"{BASE}/carteras/{cartera_id}/evolucion")
        assert r.status_code == 200
        assert r.json()["tickers_sin_dato"] == ["AAPL"]
        assert [p["valor_eur"] for p in r.json()["puntos"]] == [1000.0]
