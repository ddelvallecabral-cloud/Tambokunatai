"""Carga de apertura: el punto de partida real del tambo (queso en stock, caja, deudas de clientes y las primeras ventas).

    python manage.py cargar_apertura                       # usa datos/apertura_2026-11-23.json
    python manage.py cargar_apertura --archivo otro.json

Se corre una sola vez, después de `iniciar` (o del seed). Si ya se cargó, no hace nada.
Todo queda en la auditoría como hecho por el Administrador, con el motivo "Carga de apertura".

- Cada rodaja de queso entra como un lote aprobado marcado como *apertura*: sin leche (se elaboró antes de usar
  el sistema), con su peso exacto. No cuenta para el rendimiento ni la producción del mes.
- La caja arranca con el saldo indicado en su fecha; el flujo de caja lo suma desde ahí.
- Las deudas de clientes que no vienen de una venta del sistema quedan como cuentas por cobrar con su concepto.
- Las ventas se registran como cualquier venta: descuentan stock y quedan entregadas y cobradas.
"""
import datetime
import json
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core import auditoria
from apps.core.contexto import fijar_usuario, iniciar_contexto, terminar_contexto
from apps.core.models import Configuracion, Establecimiento
from apps.cuentas.catalogo import ADMIN
from apps.cuentas.models import Usuario
from apps.inventario import servicios as inventario
from apps.inventario.models import Item, Motivo, TipoMovimiento, Unidad
from apps.queso.models import LoteQueso
from apps.queso.servicios import aprobar_lote
from apps.ventas import servicios as ventas
from apps.ventas.models import Cliente, CuentaPorCobrar, Precio, Producto

ARCHIVO = Path(settings.BASE_DIR) / "datos" / "apertura_2026-11-23.json"
MOTIVO = "Carga de apertura"


def _gs(monto) -> str:
    return "Gs. " + f"{monto:,}".replace(",", ".")


def _fecha(texto):
    return datetime.date.fromisoformat(texto)


class Command(BaseCommand):
    help = "Carga el inventario de queso, la caja, las deudas y las primeras ventas reales (una sola vez)."

    def add_arguments(self, parser):
        parser.add_argument("--archivo", default=str(ARCHIVO), help="JSON con los datos de apertura")

    def handle(self, *args, **o):
        if LoteQueso.objects.filter(apertura=True).exists():
            self.stdout.write("La apertura ya estaba cargada: no se cambió nada.")
            return
        datos = json.loads(Path(o["archivo"]).read_text(encoding="utf-8"))
        admin = Usuario.objects.filter(roles__codigo=ADMIN, is_active=True).order_by("fecha_alta").first()
        if admin is None:
            raise CommandError("Primero hay que crear el Administrador (manage.py iniciar).")
        if not Establecimiento.objects.exists():
            raise CommandError("Primero hay que crear el establecimiento (manage.py iniciar).")

        token = iniciar_contexto()
        fijar_usuario(admin)
        try:
            with transaction.atomic():
                self._cargar(admin, datos)
        finally:
            terminar_contexto(token)

    def _cargar(self, admin, d):
        if not Precio.objects.filter(producto=Producto.QUESO, activo=True).exists():
            Precio.objects.create(producto=Producto.QUESO, precio_unitario=d["precio_queso_kg"])
            self.stdout.write(f"  precio del queso: {_gs(d['precio_queso_kg'])} por kg")

        q = d["queso"]
        previo = q.get("vendido_antes_del_recuento")
        if previo:
            self._lote(admin, _fecha(previo["fecha_lote"]), 1, Decimal(previo["kg"]), previo["nota"])
        fecha_lotes = _fecha(q["fecha_lotes"])
        for n, kg in enumerate(q["rodajas_kg"], start=1):
            self._lote(admin, fecha_lotes, n, Decimal(kg),
                       f"Rodaja {n} del inventario del {_fecha(d['fecha']):%d/%m/%y}. {q['nota']}")
        total = sum(Decimal(k) for k in q["rodajas_kg"])
        self.stdout.write(f"  queso: {len(q['rodajas_kg'])} rodajas, {total} kg")

        caja = d["caja"]
        establecimiento = Establecimiento.objects.first()
        Configuracion.objects.update_or_create(
            establecimiento=establecimiento, clave="caja.saldo_inicial",
            defaults={"valor": {"monto": caja["monto"], "fecha": caja["fecha"], "nota": caja["nota"]},
                      "descripcion": "Saldo de caja al empezar a usar el sistema (Gs.)"})
        auditoria.registrar("crear", "configuracion", establecimiento.pk, cambios={"caja.saldo_inicial": caja},
                            motivo=MOTIVO)
        self.stdout.write(f"  caja inicial: {_gs(caja['monto'])} al {caja['fecha']}")

        clientes = {}
        for c in d["clientes"]:
            clientes[c["nombre"]], _ = Cliente.objects.get_or_create(
                nombre=c["nombre"], defaults={"notas": c.get("notas", "")})

        for v in d["ventas"]:
            fecha = _fecha(v["fecha"])
            venta, _ = ventas.registrar_venta(
                admin, cliente=clientes[v["cliente"]], producto=Producto.QUESO, cantidad=Decimal(v["kg"]),
                fecha=fecha, precio_unitario=v["precio_kg"], entregada=True, cobrar_ahora=True,
                observaciones=v.get("observaciones", ""))
            self.stdout.write(f"  venta {venta.codigo}: {v['cliente']}, {v['kg']} kg, {_gs(venta.total)}")

        for c in d["cuentas_por_cobrar"]:
            cuenta = CuentaPorCobrar.objects.create(
                cliente=clientes[c["cliente"]], monto=c["monto"], concepto=c["concepto"],
                fecha_emision=_fecha(c["fecha"]), vencimiento=_fecha(c["vencimiento"]))
            auditoria.registrar("crear", "cuentas_por_cobrar", cuenta.pk, cambios={
                "cliente": c["cliente"], "monto": c["monto"], "concepto": c["concepto"],
                "vencimiento": c["vencimiento"]}, motivo=MOTIVO)
            self.stdout.write(f"  a cobrar: {c['cliente']}, {_gs(c['monto'])}")
        self.stdout.write(self.style.SUCCESS("Apertura cargada."))

    def _lote(self, admin, fecha, numero, kg, nota):
        lote = LoteQueso.objects.create(fecha=fecha, numero=numero, kg_obtenidos=kg, apertura=True,
                                        observaciones=nota)
        LoteQueso.objects.filter(pk=lote.pk).update(cerrado_por=admin)
        lote.refresh_from_db()
        inventario.registrar(admin, item=Item.QUESO, tipo=TipoMovimiento.ENTRADA, motivo=Motivo.APERTURA,
                             cantidad=kg, unidad=Unidad.KG, lote_queso=lote)
        lote.enviar()
        aprobar_lote(admin, lote, MOTIVO)
        return lote
