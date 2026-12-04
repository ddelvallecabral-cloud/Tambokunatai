"""Carga de apertura con los datos reales del 23/11/26 (hojas del dueño)."""
import datetime
from decimal import Decimal as D

import pytest
from django.core.management import call_command

from apps.core.auditoria import verificar_cadena
from apps.cuentas.models import Usuario
from apps.queso.models import LoteQueso
from apps.reportes import servicios as reportes
from apps.ventas import servicios as ventas
from apps.ventas.models import Cliente, CuentaPorCobrar, Venta

from .conftest import CLAVE


@pytest.fixture
def apertura(db, monkeypatch):
    monkeypatch.setenv("CLAVE_DUENO", CLAVE)
    call_command("iniciar", establecimiento="Tambo Lechero Kuñatai", usuario="admin", nombre="Dueño",
                 clave_desde="CLAVE_DUENO")
    call_command("cargar_apertura")
    return Usuario.objects.get(usuario="admin")


def test_queso_rodaja_por_rodaja(apertura):
    rodajas = LoteQueso.objects.filter(apertura=True, fecha=datetime.date(2026, 11, 21)).order_by("numero")
    assert rodajas.count() == 24  # la 25 es para consumo de los dueños
    assert sum(l.kg_obtenidos for l in rodajas) == D("27.225")
    assert rodajas.get(numero=23).kg_obtenidos == D("1.365")  # se guardan los gramos
    assert all(l.estado == "aprobado" and l.litros_leche == 0 for l in rodajas)
    # Stock vendible hoy: 27,225 del recuento − 3 kg (Dr. Rey) − 2 kg (Rechina).
    assert sum(f["disponible"] for f in ventas.stock_queso_vendible()) == D("22.225")


def test_ventas_cobradas(apertura):
    v = {x.cliente.nombre: x for x in Venta.objects.select_related("cliente", "cuenta")}
    assert (v["Tía Mirtha"].total, v["Tía Mirtha"].precio_unitario, v["Tía Mirtha"].fecha) == (60_000, 30_000, datetime.date(2026, 11, 22))
    assert (v["Dr. Rey"].total, v["Rechina"].total) == (120_000, 80_000)
    assert all(x.estado_venta == "cobrada" and x.cuenta.saldo == 0 for x in v.values())


def test_caja_cuadra_con_la_hoja(apertura):
    nov = reportes.flujo_caja(datetime.date(2026, 11, 1), datetime.date(2026, 11, 30))
    por_dia = {f["periodo"]: f["acumulado"] for f in nov["filas"]}
    assert por_dia[datetime.date(2026, 11, 22)] == 3_840_933  # "saldo disponible" de la hoja
    assert nov["saldo_final"] == 3_840_933 + 120_000 + 80_000
    dic = reportes.flujo_caja(datetime.date(2026, 12, 1), datetime.date(2026, 12, 31))
    assert dic["saldo_inicial"] == 4_040_933 and dic["apertura"] is None


def test_hierro_metal_se_cobra_desde_cuentas(apertura, como):
    cuenta = CuentaPorCobrar.objects.get(cliente__nombre="Hierro Metal")
    assert cuenta.venta is None and cuenta.saldo == 5_000_000
    api = como(apertura)
    lista = api.get("/api/v1/cuentas-por-cobrar").json()["results"]
    hm = next(c for c in lista if c["cliente_nombre"] == "Hierro Metal")
    assert hm["venta_codigo"] is None and "Saldo a cobrar" in hm["concepto"]
    r = api.post(f"/api/v1/cuentas-por-cobrar/{cuenta.pk}/cobrar", {"monto": 2_000_000}, format="json")
    assert r.status_code == 201 and r.json()["saldo"] == 3_000_000
    assert ventas.historial_cliente(Cliente.objects.get(nombre="Hierro Metal"))["totales"]["saldo_pendiente"] == 3_000_000
    # Una cuenta de venta se sigue cobrando desde la venta.
    otra = CuentaPorCobrar.objects.exclude(venta=None).first()
    assert api.post(f"/api/v1/cuentas-por-cobrar/{otra.pk}/cobrar", {"monto": 1}, format="json").status_code == 409


def test_no_cambia_la_produccion_del_mes(apertura):
    assert reportes.queso_entre(datetime.date(2026, 11, 1), datetime.date(2026, 11, 30))["lotes"] == 0


def test_una_sola_vez_y_auditada(apertura):
    call_command("cargar_apertura")
    assert LoteQueso.objects.filter(apertura=True).count() == 25  # 24 rodajas + lo vendido antes del recuento
    assert Venta.objects.count() == 3
    assert verificar_cadena()["integra"]


def test_operador_no_cobra_cuentas(apertura, operador, como):
    cuenta = CuentaPorCobrar.objects.get(cliente__nombre="Hierro Metal")
    assert como(operador).post(f"/api/v1/cuentas-por-cobrar/{cuenta.pk}/cobrar", {"monto": 1},
                               format="json").status_code == 403


def test_ordene_del_cuaderno(apertura):
    from apps.leche.models import LoteLeche
    from apps.rodeo.models import Animal, OrdeneVaca

    call_command("cargar_ordene")
    lotes = LoteLeche.objects.all()
    assert lotes.count() == 88 and sum(l.litros for l in lotes) == D("1226")  # sin BX
    # 25/10 a la mañana: total escrito 16 L, con la vaca tachada (11).
    assert lotes.get(fecha=datetime.date(2026, 10, 25), ordene="manana").litros == D("16")
    vacas = {o.animal.caravana: o.litros for o in OrdeneVaca.objects.filter(
        lote_leche__fecha=datetime.date(2026, 11, 29), lote_leche__ordene="manana").select_related("animal")}
    assert vacas == {"512": 3, "520": 3, "06": 3, "525": 3, "22": 3, "502": 2}
    assert lotes.get(fecha=datetime.date(2026, 11, 21), ordene="tarde").destino == "elaboracion_queso"
    assert lotes.get(fecha=datetime.date(2026, 11, 23), ordene="manana").destino == "pendiente"
    assert Animal.objects.get(caravana="15").situacion == "seca"
    call_command("cargar_ordene")
    assert LoteLeche.objects.count() == 88
