"""Carga el ordeñe por vaca pasado del cuaderno (litros por vaca, mañana y tarde).

    python manage.py cargar_ordene                       # usa datos/ordene_2026-10-09_2026-12-03.json
    python manage.py cargar_ordene --archivo otro.json

Crea las vacas que falten (por caravana) y una planilla por sesión, como si se hubiera cargado en el celular.
Las sesiones que ya tienen lote de leche no se tocan, así que se puede correr de nuevo con más días.
La leche hasta `destino_queso_hasta` queda destinada a elaborar queso; la de después, pendiente de destino.
"""
import datetime
import json
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core.contexto import fijar_usuario, iniciar_contexto, terminar_contexto
from apps.cuentas.catalogo import ADMIN
from apps.cuentas.models import Usuario
from apps.leche.models import DESTINO_PENDIENTE, LoteLeche, Ordene, TipoDestino
from apps.rodeo.models import Animal, Situacion
from apps.rodeo.servicios import registrar_ordene

ARCHIVO = Path(settings.BASE_DIR) / "datos" / "ordene_2026-10-09_2026-12-03.json"
MOTIVO = "Carga del cuaderno de ordeñe"


class Command(BaseCommand):
    help = "Carga el ordeñe por vaca de días pasados desde un JSON (no toca las sesiones ya cargadas)."

    def add_arguments(self, parser):
        parser.add_argument("--archivo", default=str(ARCHIVO))

    def handle(self, *args, **o):
        datos = json.loads(Path(o["archivo"]).read_text(encoding="utf-8"))
        admin = Usuario.objects.filter(roles__codigo=ADMIN, is_active=True).order_by("fecha_alta").first()
        if admin is None:
            raise CommandError("Primero hay que crear el Administrador (manage.py iniciar).")
        hasta_queso = datetime.date.fromisoformat(datos["destino_queso_hasta"])
        token = iniciar_contexto()
        fijar_usuario(admin)
        try:
            with transaction.atomic():
                cargadas, litros = self._cargar(admin, datos, hasta_queso)
        finally:
            terminar_contexto(token)
        self.stdout.write(self.style.SUCCESS(f"Ordeñe cargado: {cargadas} sesiones nuevas, {litros} L."))

    def _cargar(self, admin, datos, hasta_queso):
        caravanas = sorted({c for d in datos["dias"] for s in ("manana", "tarde") for c in d.get(s, {})})
        vacas = {}
        for c in caravanas:
            vacas[c], creada = Animal.objects.get_or_create(caravana=c)
            if creada:
                self.stdout.write(f"  vaca nueva en el rodeo: {c}")

        cargadas, litros = 0, Decimal(0)
        for dia in datos["dias"]:
            fecha = datetime.date.fromisoformat(dia["fecha"])
            for sesion in (Ordene.MANANA, Ordene.TARDE):
                planilla = dia.get(sesion)
                if not planilla or LoteLeche.objects.filter(fecha=fecha, ordene=sesion).exists():
                    continue
                destino = TipoDestino.ELABORACION_QUESO if fecha <= hasta_queso else DESTINO_PENDIENTE
                r = registrar_ordene(admin, fecha=fecha, ordene=sesion, destino=destino, motivo=MOTIVO,
                                     items=[{"animal": vacas[c], "litros": Decimal(l)} for c, l in planilla.items()])
                cargadas += 1
                litros += r["total"]

        for c, nota in datos.get("vacas_secas", {}).items():
            vaca = vacas.get(c) or Animal.objects.filter(caravana=c).first()
            if vaca and vaca.situacion == Situacion.EN_ORDENE:
                vaca.situacion = Situacion.SECA
                vaca.observaciones = (vaca.observaciones + "\n" + nota).strip()
                vaca.save()
                self.stdout.write(f"  vaca {c}: seca")
        return cargadas, litros
