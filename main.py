import flet as ft
import requests
import threading
import asyncio
import json
import time
import subprocess
import sys
from datetime import datetime

try:
    from plyer import notification as nativo_notif
except ImportError:
    nativo_notif = None

try:
    from bleak import BleakScanner, BleakClient
    BLE_DISPONIBLE = True
except ImportError:
    BLE_DISPONIBLE = False

# UUIDs estándar Nordic UART Service (NUS) para ESP32 MicroPython
UART_RX_CHAR_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"  # App -> ESP32
UART_TX_CHAR_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"  # ESP32 -> App
NOMBRE_BLE_ESP32 = "PetFeeder_BLE"
TAM_FRAGMENTO_BLE = 20  # cabe en el MTU mínimo; el ESP32 reensambla por "\n"

INTERVALO_POLL_S = 1.0
FALLOS_PARA_BLE = 3
REINTENTO_WIFI_S = 10.0
BLOQUEO_SYNC_S = 4.0  # ignora el eco del ESP32 justo después de un cambio local


def enviar_notificacion_externa(titulo: str, mensaje: str):
    """Muestra la notificación fuera de la app (barra de Android o escritorio)."""
    def _notificar():
        try:
            if nativo_notif:
                nativo_notif.notify(
                    title=titulo,
                    message=mensaje,
                    app_name="PetFeeder",
                    timeout=5,
                )
                return
        except Exception:
            pass

        if sys.platform.startswith("linux"):
            try:
                subprocess.Popen(["notify-send", "-a", "PetFeeder", titulo, mensaje])
            except Exception:
                pass

    threading.Thread(target=_notificar, daemon=True).start()


def pct_entre(d: float, vacio: float, lleno: float) -> float:
    if vacio == lleno:
        return 0.0
    p = (vacio - d) / (vacio - lleno) * 100.0
    return max(0.0, min(100.0, p))


# =========================================================
# ENLACE BLUETOOTH (bleak en su propio hilo + event loop)
# =========================================================
class EnlaceBLE:
    def __init__(self, al_recibir, al_cambiar_estado):
        self.al_recibir = al_recibir
        self.al_cambiar_estado = al_cambiar_estado
        self.cliente = None
        self.conectado = False
        self._conectando = False
        self._buffer = b""
        self._lock_envio = None
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True).start()

    def _ejecutar(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def conectar(self):
        if self.conectado or self._conectando:
            return
        self._conectando = True
        self._ejecutar(self._conectar())

    async def _conectar(self):
        try:
            dispositivo = await BleakScanner.find_device_by_name(NOMBRE_BLE_ESP32, timeout=6.0)
            if dispositivo is None:
                self.al_cambiar_estado(False, "No se encontró el PetFeeder por Bluetooth.")
                return
            self.cliente = BleakClient(dispositivo, disconnected_callback=self._al_desconectar)
            await self.cliente.connect()
            await self.cliente.start_notify(UART_TX_CHAR_UUID, self._al_notificar)
            self._buffer = b""
            self.conectado = True
            self.al_cambiar_estado(True, "Enlace Bluetooth establecido.")
        except Exception as ex:
            self.conectado = False
            self.al_cambiar_estado(False, f"Error BLE: {ex}")
        finally:
            self._conectando = False

    def _al_desconectar(self, _cliente):
        if self.conectado:
            self.conectado = False
            self.al_cambiar_estado(False, "Se perdió el enlace Bluetooth.")

    def _al_notificar(self, _caracteristica, datos: bytearray):
        self._buffer += bytes(datos)
        while b"\n" in self._buffer:
            linea, self._buffer = self._buffer.split(b"\n", 1)
            try:
                self.al_recibir(json.loads(linea.decode("utf-8")))
            except (ValueError, UnicodeDecodeError):
                pass  # fragmento perdido: se resincroniza con la siguiente línea
        if len(self._buffer) > 4096:
            self._buffer = b""

    def enviar(self, comando: dict) -> bool:
        if not self.conectado:
            return False
        self._ejecutar(self._enviar(json.dumps(comando) + "\n"))
        return True

    async def _enviar(self, texto: str):
        if self._lock_envio is None:
            self._lock_envio = asyncio.Lock()
        datos = texto.encode("utf-8")
        async with self._lock_envio:  # evita que dos comandos intercalen fragmentos
            try:
                for i in range(0, len(datos), TAM_FRAGMENTO_BLE):
                    await self.cliente.write_gatt_char(
                        UART_RX_CHAR_UUID, datos[i:i + TAM_FRAGMENTO_BLE], response=True
                    )
            except Exception as ex:
                self.al_cambiar_estado(self.conectado, f"Error enviando por BLE: {ex}")

    def desconectar(self):
        self._ejecutar(self._desconectar())

    async def _desconectar(self):
        cliente = self.cliente
        self.conectado = False
        if cliente:
            try:
                await cliente.disconnect()
            except Exception:
                pass


def main(page: ft.Page):
    page.title = "PetFeeder Híbrido (Wi-Fi / BLE)"
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = "#121212"
    page.padding = 0
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER
    page.scroll = ft.ScrollMode.ADAPTIVE
    try:
        page.window.width = 430
        page.window.height = 900
    except Exception:
        pass

    # =========================================================
    # CALIBRACIÓN DE LOS 2 SENSORES ULTRASÓNICOS (en cm)
    # Debe coincidir con el main.py del ESP32
    # =========================================================
    TOLVA_VACIA_CM = 10.0
    TOLVA_LLENA_CM = 3.0
    ALERTA_TOLVA_PCT = 15.0
    REARME_ALERTA_TOLVA_PCT = 30.0

    PLATO_VACIO_CM = 5.5
    PLATO_LLENO_CM = 4.5
    UMBRAL_OMITIR_PORCENTAJE = 25.0

    estado = {
        "conectado": False,
        "modo_preferido": "AUTO",       # "AUTO" (Wi-Fi -> BLE) o "BLE" (Solo Bluetooth)
        "transporte_activo": "NINGUNO",  # "WIFI", "BLE" o "NINGUNO"
        "fallos_wifi": 0,
        "ultimo_intento_wifi": 0.0,
        "cola_comandos": [],
        "ip": "192.168.1.85",
        "activo": True,
        "horarios": ["09:00", "13:00", "17:00"],
        "segundos": 1.5,
        "ejecutando": True,
        "dist_plato_cm": PLATO_VACIO_CM,
        "porcentaje_plato": 0.0,
        "porcentaje_tolva": 0.0,
        "ultima_porcion_pct": 0.0,
        "dispensando": False,
        "ultimo_evento_id": None,
        "alerta_tolva_enviada": False,
        "notificaciones": [],
        "bloqueo_horarios_hasta": 0.0,
        "bloqueo_activo_hasta": 0.0,
        "bloqueo_segundos_hasta": 0.0,
    }

    lock_ui = threading.RLock()
    enlace_ble = None  # se crea al final de main()

    # =========================================================
    # COMPONENTE VISUAL: CILINDRO DE CAPACIDAD
    # =========================================================
    ALTURA_CILINDRO = 135
    ANCHO_CILINDRO = 86

    def crear_cilindro(color_inicial: str):
        relleno = ft.Container(
            width=ANCHO_CILINDRO,
            height=4,
            bgcolor=color_inicial,
            border_radius=ft.BorderRadius.only(bottom_left=16, bottom_right=16, top_left=4, top_right=4),
            animate=ft.Animation(400, ft.AnimationCurve.EASE_OUT),
        )
        txt_pct = ft.Text("0 %", size=18, weight=ft.FontWeight.BOLD, color="white")
        tapa_superior = ft.Container(
            width=ANCHO_CILINDRO,
            height=14,
            bgcolor="#3a3f4b",
            border=ft.Border.all(1.5, "#626a7d"),
            border_radius=ft.BorderRadius.all(45),
        )
        cuerpo = ft.Container(
            width=ANCHO_CILINDRO,
            height=ALTURA_CILINDRO,
            bgcolor="#1b1e24",
            border=ft.Border.all(1.5, "#525866"),
            border_radius=ft.BorderRadius.only(
                top_left=10, top_right=10, bottom_left=18, bottom_right=18
            ),
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
            content=ft.Stack(
                controls=[
                    ft.Container(alignment=ft.Alignment.BOTTOM_CENTER, content=relleno),
                    ft.Container(
                        left=10,
                        top=6,
                        bottom=6,
                        width=10,
                        bgcolor="#18ffffff",
                        border_radius=8,
                    ),
                    ft.Container(alignment=ft.Alignment.CENTER, content=txt_pct),
                ]
            ),
        )

        widget_cilindro = ft.Column(
            spacing=0,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[tapa_superior, cuerpo],
        )
        return widget_cilindro, relleno, txt_pct

    def actualizar_cilindro(relleno: ft.Container, txt_pct: ft.Text, porcentaje: float, color: str, texto_custom: str = None):
        pct_clamped = max(0.0, min(100.0, porcentaje))
        altura_px = max(4, int((pct_clamped / 100.0) * (ALTURA_CILINDRO - 4)))
        relleno.height = altura_px
        relleno.bgcolor = color
        txt_pct.value = texto_custom if texto_custom else f"{pct_clamped:.0f} %"

    # =========================================================
    # SISTEMA DE NOTIFICACIONES
    # =========================================================
    lista_notif_col = ft.Column(spacing=6)
    txt_aviso_principal = ft.Text(
        "Bienvenido a PetFeeder.",
        size=12,
        color="#8be9fd",
        text_align=ft.TextAlign.CENTER,
    )

    def redibujar_notificaciones():
        lista_notif_col.controls.clear()
        for h_notif, msg_notif, col_notif in estado["notificaciones"]:
            lista_notif_col.controls.append(
                ft.Container(
                    bgcolor="#252830",
                    border_radius=8,
                    padding=8,
                    content=ft.Row(
                        controls=[
                            ft.Text(h_notif, size=11, color="#888888", weight=ft.FontWeight.BOLD),
                            ft.Text(msg_notif, size=12, color=col_notif, expand=True),
                        ]
                    ),
                )
            )

    def registrar_notificacion(mensaje: str, tipo: str = "info", externa: bool = False, titulo_ext: str = "PetFeeder"):
        with lock_ui:
            hora = datetime.now().strftime("%H:%M:%S")
            colores = {
                "info": "#8be9fd",
                "ok": "#50fa7b",
                "alerta": "#ffb86c",
                "error": "#ff5555",
            }
            color = colores.get(tipo, "#8be9fd")

            txt_aviso_principal.value = mensaje
            txt_aviso_principal.color = color

            if estado["notificaciones"] and estado["notificaciones"][0][1] == mensaje and not externa:
                page.update()
                return

            if externa:
                enviar_notificacion_externa(titulo_ext, mensaje)

            estado["notificaciones"].insert(0, (hora, mensaje, color))
            estado["notificaciones"] = estado["notificaciones"][:15]
            redibujar_notificaciones()
            page.update()

    def limpiar_notificaciones(e):
        with lock_ui:
            estado["notificaciones"] = []
            redibujar_notificaciones()
            page.update()

    # =========================================================
    # 1. CABECERA Y CONEXIÓN HÍBRIDA (WI-FI + BLUETOOTH BLE)
    # =========================================================
    txt_conexion = ft.Text("● Desconectado", color="#ff5555", weight=ft.FontWeight.BOLD, size=13)

    def actualizar_indicador_conexion():
        if not estado["conectado"]:
            txt_conexion.value, txt_conexion.color = "● Desconectado", "#ff5555"
        elif estado["transporte_activo"] == "WIFI":
            txt_conexion.value, txt_conexion.color = "● Wi-Fi", "#50fa7b"
        elif estado["transporte_activo"] == "BLE":
            txt_conexion.value, txt_conexion.color = "● Bluetooth", "#bd93f9"
        else:
            txt_conexion.value, txt_conexion.color = "● Buscando...", "#f1fa8c"
        page.update()

    header = ft.Container(
        bgcolor="#1e1e1e",
        border_radius=12,
        padding=12,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Row(
                    spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Icon(ft.Icons.PETS, color="#8be9fd", size=24),
                        ft.Text("PET FEEDER", size=17, weight=ft.FontWeight.BOLD),
                    ],
                ),
                txt_conexion,
            ],
        ),
    )

    input_ip = ft.TextField(
        label="IP del ESP32",
        value=estado["ip"],
        height=46,
        text_size=14,
        text_align=ft.TextAlign.CENTER,
        expand=True,
        border_radius=10,
    )

    def cambiar_modo_red(e):
        estado["modo_preferido"] = selector_modo.value
        estado["fallos_wifi"] = 0
        estado["ultimo_intento_wifi"] = 0.0
        if selector_modo.value == "BLE":
            input_ip.disabled = True
            if not BLE_DISPONIBLE:
                registrar_notificacion("BLE no disponible: instala 'bleak'.", "error")
            else:
                registrar_notificacion("Modo Bluetooth directo seleccionado.", "info")
            if estado["transporte_activo"] == "WIFI":
                estado["transporte_activo"] = "NINGUNO"
        else:
            input_ip.disabled = False
            registrar_notificacion("Modo Automático: Wi-Fi con respaldo BLE.", "info")
        actualizar_indicador_conexion()

    selector_modo = ft.Dropdown(
        value="AUTO",
        width=135,
        text_size=12,
        border_radius=10,
        options=[
            ft.dropdown.Option("AUTO", "Wi-Fi → BLE"),
            ft.dropdown.Option("BLE", "Solo BLE"),
        ],
        on_select=cambiar_modo_red,
    )

    def alternar_conexion(e):
        if not estado["conectado"]:
            ip = input_ip.value.strip()
            if estado["modo_preferido"] == "AUTO" and not ip:
                registrar_notificacion("Ingresa la IP del ESP32 o cambia a Solo BLE.", "error")
                return
            if estado["modo_preferido"] == "BLE" and not BLE_DISPONIBLE:
                registrar_notificacion("BLE no disponible: instala 'bleak'.", "error")
                return
            estado["ip"] = ip
            estado["fallos_wifi"] = 0
            estado["ultimo_intento_wifi"] = 0.0
            estado["transporte_activo"] = "NINGUNO"
            estado["ultimo_evento_id"] = None
            estado["conectado"] = True
            btn_conectar.content = "Desconectar"
            btn_conectar.bgcolor = "#dc3545"
            registrar_notificacion("Iniciando enlace con el ESP32...", "info")
        else:
            estado["conectado"] = False
            estado["transporte_activo"] = "NINGUNO"
            if enlace_ble and enlace_ble.conectado:
                enlace_ble.desconectar()
            btn_conectar.content = "Conectar"
            btn_conectar.bgcolor = "#1f6aa5"
            registrar_notificacion("Desconectado del ESP32.", "error")
        actualizar_indicador_conexion()

    btn_conectar = ft.Button(
        content="Conectar",
        bgcolor="#1f6aa5",
        color="white",
        height=46,
        on_click=alternar_conexion,
    )

    wifi_bar = ft.Column(
        spacing=8,
        controls=[
            ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[input_ip, selector_modo],
            ),
            ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                controls=[
                    ft.Container(expand=True, content=btn_conectar),
                ],
            ),
        ],
    )

    # =========================================================
    # 2. PANEL DE SENSORES CON CILINDROS GEMELOS CENTRADOS
    # =========================================================
    txt_estado_sis = ft.Text("Activo", color="#50fa7b", weight=ft.FontWeight.BOLD, size=14)

    def pintar_estado_sistema(activo: bool):
        txt_estado_sis.value = "Activo" if activo else "Desactivado"
        txt_estado_sis.color = "#50fa7b" if activo else "#ff5555"

    def cambiar_estado_sistema(e):
        estado["activo"] = switch_activo.value
        estado["bloqueo_activo_hasta"] = time.time() + BLOQUEO_SYNC_S
        pintar_estado_sistema(switch_activo.value)
        msg = "Sistema ACTIVADO." if switch_activo.value else "Sistema DESACTIVADO."
        registrar_notificacion(msg, "ok" if switch_activo.value else "alerta")
        enviar_comando({"comando": "ESTADO_SISTEMA", "activo": switch_activo.value})

    switch_activo = ft.Switch(value=True, active_color="#50fa7b", on_change=cambiar_estado_sistema)
    txt_prog_activa = ft.Text(
        "09:00  |  13:00  |  17:00",
        size=15,
        weight=ft.FontWeight.BOLD,
        color="#8be9fd",
        text_align=ft.TextAlign.CENTER,
    )
    txt_hora_esp32 = ft.Text(
        "Hora del dispensador: --:--",
        size=11,
        color="#888888",
        text_align=ft.TextAlign.CENTER,
    )

    cilindro_plato, relleno_plato, txt_pct_plato = crear_cilindro("#50fa7b")
    cilindro_tolva, relleno_tolva, txt_pct_tolva = crear_cilindro("#bd93f9")
    txt_pct_tolva.value = "-- %"

    txt_dist_plato = ft.Text("Distancia: -- cm", size=11, color="#bbbbbb", text_align=ft.TextAlign.CENTER)
    txt_dist_tolva = ft.Text("Distancia: -- cm", size=11, color="#bbbbbb", text_align=ft.TextAlign.CENTER)

    txt_porcion_servida = ft.Text(
        "Última porción servida: +0 % de plato",
        size=13,
        weight=ft.FontWeight.BOLD,
        color="#8be9fd",
        text_align=ft.TextAlign.CENTER,
    )
    txt_flujo_croquetas = ft.Text(
        "● Sin vaciado de croquetas",
        size=12,
        weight=ft.FontWeight.BOLD,
        color="#aaaaaa",
        text_align=ft.TextAlign.CENTER,
    )

    # Tiempo de apertura por porción
    txt_segundos = ft.Text(
        f"Apertura por porción: {estado['segundos']:.1f} s",
        size=12,
        color="#bbbbbb",
        text_align=ft.TextAlign.CENTER,
    )

    def segundos_cambiando(e):
        txt_segundos.value = f"Apertura por porción: {slider_segundos.value:.1f} s"
        page.update()

    def segundos_confirmados(e):
        estado["segundos"] = round(slider_segundos.value, 1)
        estado["bloqueo_segundos_hasta"] = time.time() + BLOQUEO_SYNC_S
        registrar_notificacion(f"Porción ajustada a {estado['segundos']:.1f} s de apertura.", "info")
        enviar_comando({"comando": "CONFIGURAR", "segundos": estado["segundos"]})

    slider_segundos = ft.Slider(
        min=0.5,
        max=5.0,
        divisions=9,
        value=estado["segundos"],
        label="{value} s",
        active_color="#8be9fd",
        on_change=segundos_cambiando,
        on_change_end=segundos_confirmados,
    )

    panel_sensores = ft.Container(
        bgcolor="#1e1e1e",
        border_radius=12,
        padding=14,
        content=ft.Column(
            spacing=10,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("Estado del sistema:", size=13, color="#bbbbbb"),
                        ft.Row(spacing=6, controls=[txt_estado_sis, switch_activo]),
                    ],
                ),
                ft.Column(
                    spacing=2,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Text("Horarios programados en el dispensador:", size=12, color="#aaaaaa"),
                        txt_prog_activa,
                        txt_hora_esp32,
                    ],
                ),
                ft.Divider(height=1, color="#333333"),
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_EVENLY,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                    controls=[
                        ft.Container(
                            bgcolor="#262930",
                            border_radius=12,
                            padding=12,
                            expand=True,
                            content=ft.Column(
                                spacing=6,
                                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Text("🥣 PLATO", size=13, weight=ft.FontWeight.BOLD, color="#8be9fd"),
                                    cilindro_plato,
                                    txt_dist_plato,
                                ],
                            ),
                        ),
                        ft.Container(width=8),
                        ft.Container(
                            bgcolor="#262930",
                            border_radius=12,
                            padding=12,
                            expand=True,
                            content=ft.Column(
                                spacing=6,
                                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                controls=[
                                    ft.Text("📡 CONTENEDOR", size=13, weight=ft.FontWeight.BOLD, color="#bd93f9"),
                                    cilindro_tolva,
                                    txt_dist_tolva,
                                ],
                            ),
                        ),
                    ],
                ),
                ft.Container(
                    bgcolor="#262930",
                    border_radius=10,
                    padding=10,
                    width=float("inf"),
                    content=ft.Column(
                        spacing=4,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        controls=[
                            txt_porcion_servida,
                            txt_flujo_croquetas,
                            txt_segundos,
                            slider_segundos,
                        ],
                    ),
                ),
            ],
        ),
    )

    # =========================================================
    # 3. MODALES (HORARIOS Y QUÉ ES / QUIÉNES SOMOS)
    # =========================================================
    lista_horarios_col = ft.Column(spacing=6)
    input_nueva_hora = ft.TextField(hint_text="HH:MM (ej. 20:00)", text_align=ft.TextAlign.CENTER, width=170)

    def refrescar_modal_horarios():
        lista_horarios_col.controls.clear()
        for h in sorted(estado["horarios"]):
            lista_horarios_col.controls.append(
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text(f"🕒  {h}", size=16, weight=ft.FontWeight.BOLD),
                        ft.IconButton(
                            icon=ft.Icons.REMOVE_CIRCLE,
                            icon_color="#dc3545",
                            on_click=lambda e, hora=h: eliminar_hora(hora),
                        ),
                    ],
                )
            )
        if not estado["horarios"]:
            lista_horarios_col.controls.append(
                ft.Text("Sin horarios programados", size=13, color="#888888")
            )

    def pintar_horarios():
        texto = "  |  ".join(estado["horarios"]) if estado["horarios"] else "Sin horarios"
        txt_prog_activa.value = texto
        return texto

    def agregar_hora(e):
        nueva = input_nueva_hora.value.strip()
        if len(nueva) == 4 and nueva[1] == ":":
            nueva = "0" + nueva  # permite "9:30"
        if len(nueva) == 5 and nueva[2] == ":":
            hh, mm = nueva.split(":")
            if hh.isdigit() and mm.isdigit() and 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59:
                if nueva in estado["horarios"]:
                    registrar_notificacion(f"{nueva} ya está programado.", "info")
                    return
                estado["horarios"].append(nueva)
                estado["horarios"].sort()
                input_nueva_hora.value = ""
                refrescar_modal_horarios()
                sincronizar_horarios()
                return
        registrar_notificacion("Formato inválido. Usa HH:MM (ej. 09:00)", "alerta")

    def eliminar_hora(hora):
        if hora in estado["horarios"]:
            estado["horarios"].remove(hora)
            refrescar_modal_horarios()
            sincronizar_horarios()

    def sincronizar_horarios():
        estado["bloqueo_horarios_hasta"] = time.time() + BLOQUEO_SYNC_S
        texto = pintar_horarios()
        registrar_notificacion(f"Horarios actualizados: {texto}", "info")
        enviar_comando({"comando": "ACTUALIZAR_HORARIOS", "horas": estado["horarios"]})

    modal_horarios = ft.AlertDialog(
        title=ft.Text("Programación de horarios", text_align=ft.TextAlign.CENTER),
        content=ft.Column(
            tight=True,
            width=260,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                lista_horarios_col,
                ft.Divider(),
                ft.Row(
                    alignment=ft.MainAxisAlignment.CENTER,
                    controls=[
                        input_nueva_hora,
                        ft.IconButton(icon=ft.Icons.ADD_CIRCLE, icon_color="#28a745", icon_size=34, on_click=agregar_hora),
                    ],
                ),
            ],
        ),
        actions=[ft.TextButton("Cerrar", on_click=lambda e: page.pop_dialog())],
    )

    modal_info = ft.AlertDialog(
        title=ft.Text("¿Qué es / Quiénes somos?", text_align=ft.TextAlign.CENTER),
        content=ft.Text(
            "PetFeeder — Dispensador Inteligente Híbrido:\n\n"
            "• Conexión Dual: opera por Wi-Fi local y conmuta automáticamente a Bluetooth BLE "
            "si no hay red disponible.\n"
            "• Horarios autónomos: el dispensador guarda y ejecuta los horarios por sí mismo, "
            "aunque la app esté cerrada.\n"
            "• Cilindro Contenedor y Plato: monitoreo ultrasónico en tiempo real.\n"
            "• Protección automática: si el plato tiene >= 25% de alimento, omite el llenado.",
            text_align=ft.TextAlign.LEFT,
        ),
        actions=[ft.TextButton("Entendido", on_click=lambda e: page.pop_dialog())],
    )

    def abrir_horarios(e):
        refrescar_modal_horarios()
        page.show_dialog(modal_horarios)

    # =========================================================
    # 4. ENVÍO DE COMANDOS (Wi-Fi, BLE o cola)
    # =========================================================
    def comando_hora():
        n = datetime.now()
        return {"comando": "SET_HORA", "t": [n.year, n.month, n.day, n.hour, n.minute, n.second]}

    def encolar(cmd: dict):
        # Nunca se encola un servido: servir comida tarde es peor que no servirla
        if cmd.get("comando") == "SERVIR_MANUAL":
            return
        cola = [c for c in estado["cola_comandos"] if c.get("comando") != cmd.get("comando")]
        cola.append(cmd)
        estado["cola_comandos"] = cola

    def _post_wifi(cmd: dict):
        try:
            r = requests.post(f"http://{estado['ip']}/comando", json=cmd, timeout=3)
            r.raise_for_status()
        except requests.RequestException:
            encolar(cmd)
            if cmd.get("comando") == "SERVIR_MANUAL":
                registrar_notificacion("No se pudo enviar la orden de servido.", "error")
            else:
                registrar_notificacion("Sin respuesta del ESP32; el cambio se reenviará.", "alerta")

    def enviar_comando(cmd: dict):
        transporte = estado["transporte_activo"]
        if transporte == "WIFI":
            threading.Thread(target=_post_wifi, args=(cmd,), daemon=True).start()
        elif transporte == "BLE" and enlace_ble and enlace_ble.enviar(cmd):
            pass
        else:
            encolar(cmd)

    def vaciar_cola():
        pendientes = estado["cola_comandos"]
        estado["cola_comandos"] = []
        for cmd in pendientes:
            enviar_comando(cmd)

    def activar_transporte(transporte: str, mensaje: str):
        estado["transporte_activo"] = transporte
        estado["fallos_wifi"] = 0
        actualizar_indicador_conexion()
        registrar_notificacion(mensaje, "ok")
        enviar_comando(comando_hora())  # el ESP32 necesita hora para los horarios
        vaciar_cola()

    # =========================================================
    # 5. BOTONES DE CONTROL CENTRADOS
    # =========================================================
    def intentar_dispensar(origen: str = "manual"):
        if not estado["conectado"] or estado["transporte_activo"] == "NINGUNO":
            registrar_notificacion("No hay enlace con el ESP32.", "error")
            return
        if not estado["activo"]:
            registrar_notificacion("El sistema está desactivado. Actívalo para servir.", "alerta")
            return
        if estado["dispensando"]:
            registrar_notificacion("Ya se está sirviendo una porción.", "info")
            return
        if estado["porcentaje_plato"] >= UMBRAL_OMITIR_PORCENTAJE:
            razon = (
                f"Llenado omitido ({origen}): El plato aún tiene {estado['porcentaje_plato']:.0f}% "
                f"de alimento ({estado['dist_plato_cm']:.1f} cm). No se accionó el motor."
            )
            registrar_notificacion(razon, "alerta")
            return

        enviar_comando({"comando": "SERVIR_MANUAL", "segundos": estado["segundos"]})
        registrar_notificacion(f"Orden de servido enviada ({estado['segundos']:.1f} s).", "info")

    btn_servir = ft.Button(
        content="Servir ahora",
        icon=ft.Icons.RESTAURANT,
        bgcolor="#28a745",
        color="white",
        height=48,
        expand=True,
        on_click=lambda e: intentar_dispensar("manual"),
    )

    botones = ft.Column(
        spacing=8,
        controls=[
            ft.Row(controls=[btn_servir]),
            ft.Row(
                controls=[
                    ft.OutlinedButton(
                        content="Horarios",
                        icon=ft.Icons.SCHEDULE,
                        height=44,
                        expand=True,
                        on_click=abrir_horarios,
                    ),
                    ft.OutlinedButton(
                        content="¿Qué es?",
                        icon=ft.Icons.INFO_OUTLINE,
                        height=44,
                        expand=True,
                        on_click=lambda e: page.show_dialog(modal_info),
                    ),
                ]
            ),
        ],
    )

    panel_notif = ft.Container(
        bgcolor="#1e1e1e",
        border_radius=12,
        padding=12,
        content=ft.Column(
            spacing=8,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Text("Notificaciones", size=14, weight=ft.FontWeight.BOLD),
                        ft.IconButton(
                            icon=ft.Icons.DELETE_SWEEP,
                            icon_color="#888888",
                            tooltip="Limpiar",
                            on_click=limpiar_notificaciones,
                        ),
                    ],
                ),
                txt_aviso_principal,
                lista_notif_col,
            ],
        ),
    )

    # =========================================================
    # 6. APLICAR EL ESTADO QUE MANDA EL ESP32
    # =========================================================
    def notificar_evento(ev: dict):
        tipo = ev.get("tipo", "")
        etiqueta = "programado" if ev.get("origen") == "horario" else "manual"
        hora = ev.get("hora", "--:--")

        if tipo == "servido":
            porcion = float(ev.get("plato_despues", 0)) - float(ev.get("plato_antes", 0))
            estado["ultima_porcion_pct"] = porcion
            txt_porcion_servida.value = (
                f"Última porción servida: {porcion:+.0f} % de plato ({float(ev.get('segundos', 0)):.1f} s)"
            )
            extra = " Se cerró antes: plato lleno." if ev.get("cierre") == "plato_lleno" else ""
            registrar_notificacion(
                f"Porción servida ({etiqueta}, {hora}): {porcion:+.0f} % de plato.{extra}",
                "ok", externa=True, titulo_ext="Comida servida",
            )
        elif tipo == "omitido":
            registrar_notificacion(
                f"Llenado omitido ({etiqueta}, {hora}): el plato aún tiene {ev.get('plato_pct', 0)} %.",
                "alerta", externa=(etiqueta == "programado"), titulo_ext="Llenado omitido",
            )
        elif tipo == "bloqueado":
            registrar_notificacion(
                "Servido bloqueado: el contenedor está vacío.",
                "error", externa=True, titulo_ext="Contenedor vacío",
            )
        elif tipo == "ignorado":
            registrar_notificacion(f"Orden {etiqueta} ignorada: el sistema está desactivado.", "alerta")
        elif tipo == "ocupado":
            registrar_notificacion("El dispensador ya estaba sirviendo una porción.", "info")

    def aplicar_estado(data: dict):
        if not isinstance(data, dict):
            return
        with lock_ui:
            ahora = time.time()

            try:
                d_plato = float(data.get("distancia_plato_cm", estado["dist_plato_cm"]))
                d_tolva = float(data.get("distancia_tolva_cm", TOLVA_VACIA_CM))
            except (TypeError, ValueError):
                return

            pct_plato = pct_entre(d_plato, PLATO_VACIO_CM, PLATO_LLENO_CM)
            pct_tolva = pct_entre(d_tolva, TOLVA_VACIA_CM, TOLVA_LLENA_CM)
            estado["dist_plato_cm"] = d_plato
            estado["porcentaje_plato"] = pct_plato
            estado["porcentaje_tolva"] = pct_tolva

            actualizar_cilindro(relleno_plato, txt_pct_plato, pct_plato, "#50fa7b")
            if pct_tolva <= ALERTA_TOLVA_PCT:
                color_tolva = "#ff5555"
            elif pct_tolva <= 40:
                color_tolva = "#ffb86c"
            else:
                color_tolva = "#bd93f9"
            actualizar_cilindro(relleno_tolva, txt_pct_tolva, pct_tolva, color_tolva)
            txt_dist_plato.value = f"Distancia: {d_plato:.1f} cm"
            txt_dist_tolva.value = f"Distancia: {d_tolva:.1f} cm"

            # Flujo de croquetas
            estado["dispensando"] = bool(data.get("dispensando", False))
            if estado["dispensando"]:
                txt_flujo_croquetas.value = "● Vaciando croquetas..."
                txt_flujo_croquetas.color = "#f1fa8c"
            else:
                txt_flujo_croquetas.value = "● Sin vaciado de croquetas"
                txt_flujo_croquetas.color = "#aaaaaa"

            # Estado del sistema (el ESP32 es la fuente de verdad)
            if "activo" in data and ahora > estado["bloqueo_activo_hasta"]:
                activo = bool(data["activo"])
                if activo != estado["activo"]:
                    estado["activo"] = activo
                    switch_activo.value = activo
                    pintar_estado_sistema(activo)

            # Horarios guardados en el ESP32
            horas = data.get("horarios")
            if isinstance(horas, list) and ahora > estado["bloqueo_horarios_hasta"]:
                horas = sorted(str(h) for h in horas)
                if horas != estado["horarios"]:
                    estado["horarios"] = horas
                    pintar_horarios()
                    refrescar_modal_horarios()

            # Segundos por porción
            if "segundos" in data and ahora > estado["bloqueo_segundos_hasta"]:
                try:
                    seg = round(float(data["segundos"]), 1)
                    if seg != estado["segundos"]:
                        estado["segundos"] = seg
                        slider_segundos.value = seg
                        txt_segundos.value = f"Apertura por porción: {seg:.1f} s"
                except (TypeError, ValueError):
                    pass

            # Reloj del dispensador
            sufijo = "" if data.get("hora_valida") else " (sin sincronizar)"
            txt_hora_esp32.value = f"Hora del dispensador: {data.get('hora', '--:--')}{sufijo}"

            # Alerta del contenedor con histéresis
            if pct_tolva <= ALERTA_TOLVA_PCT and not estado["alerta_tolva_enviada"]:
                estado["alerta_tolva_enviada"] = True
                registrar_notificacion(
                    f"Contenedor casi vacío ({pct_tolva:.0f} %). Rellénalo.",
                    "error", externa=True, titulo_ext="Contenedor bajo",
                )
            elif pct_tolva >= REARME_ALERTA_TOLVA_PCT:
                estado["alerta_tolva_enviada"] = False

            # Eventos nuevos del ESP32
            ev = data.get("evento")
            if isinstance(ev, dict):
                ev_id = int(ev.get("id", 0))
                ultimo = estado["ultimo_evento_id"]
                if ultimo is None or ev_id < ultimo:
                    estado["ultimo_evento_id"] = ev_id  # primera lectura o ESP32 reiniciado
                elif ev_id > ultimo:
                    estado["ultimo_evento_id"] = ev_id
                    notificar_evento(ev)

            page.update()

    # =========================================================
    # 7. CICLO DE COMUNICACIÓN (Wi-Fi con respaldo BLE)
    # =========================================================
    def leer_estado_wifi(timeout: float):
        ip = estado["ip"]
        if not ip:
            return None
        try:
            r = requests.get(f"http://{ip}/estado", timeout=timeout)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError):
            return None

    def asegurar_ble():
        if enlace_ble is None:
            registrar_notificacion("BLE no disponible: instala 'bleak'.", "error")
            return
        if not enlace_ble.conectado:
            if estado["transporte_activo"] != "BLE":
                estado["transporte_activo"] = "NINGUNO"
                actualizar_indicador_conexion()
            enlace_ble.conectar()

    def ble_estado_cambiado(conectado: bool, mensaje: str):
        if conectado:
            sobra = (not estado["conectado"]) or (
                estado["modo_preferido"] == "AUTO" and estado["transporte_activo"] == "WIFI"
            )
            if sobra:
                enlace_ble.desconectar()
                return
            activar_transporte("BLE", mensaje)
        else:
            if estado["transporte_activo"] == "BLE":
                estado["transporte_activo"] = "NINGUNO"
                actualizar_indicador_conexion()
            if estado["conectado"]:
                registrar_notificacion(mensaje, "alerta")

    def ble_datos(data: dict):
        if estado["transporte_activo"] == "BLE":
            aplicar_estado(data)

    def ciclo_comunicacion():
        if not estado["conectado"]:
            if enlace_ble and enlace_ble.conectado:
                enlace_ble.desconectar()
            return

        if estado["modo_preferido"] == "BLE":
            asegurar_ble()
            return

        # Modo AUTO
        usando_ble = estado["transporte_activo"] == "BLE"
        if usando_ble and time.time() - estado["ultimo_intento_wifi"] < REINTENTO_WIFI_S:
            return  # por BLE el estado llega solo, por notificaciones
        estado["ultimo_intento_wifi"] = time.time()

        datos = leer_estado_wifi(timeout=1.0 if usando_ble else 2.0)
        if datos is not None:
            if estado["transporte_activo"] != "WIFI":
                if usando_ble and enlace_ble:
                    enlace_ble.desconectar()
                activar_transporte("WIFI", "Enlace Wi-Fi establecido.")
            aplicar_estado(datos)
            return

        if usando_ble:
            return

        estado["fallos_wifi"] += 1
        if estado["fallos_wifi"] < FALLOS_PARA_BLE:
            return

        if estado["transporte_activo"] == "WIFI":
            estado["transporte_activo"] = "NINGUNO"
            actualizar_indicador_conexion()
            registrar_notificacion("Se perdió el Wi-Fi. Buscando por Bluetooth...", "alerta")

        if BLE_DISPONIBLE:
            asegurar_ble()
        elif estado["fallos_wifi"] == FALLOS_PARA_BLE:
            registrar_notificacion("El ESP32 no responde por Wi-Fi y BLE no está disponible.", "error")

    def bucle_comunicacion():
        while estado["ejecutando"]:
            try:
                ciclo_comunicacion()
            except Exception as ex:
                print("Error en el ciclo de comunicación:", ex)
            time.sleep(INTERVALO_POLL_S)

    # =========================================================
    # 8. MONTAJE DE LA PÁGINA Y ARRANQUE
    # =========================================================
    page.add(
        ft.SafeArea(
            content=ft.Container(
                padding=14,
                content=ft.Column(
                    spacing=12,
                    controls=[header, wifi_bar, panel_sensores, botones, panel_notif],
                ),
            )
        )
    )

    if BLE_DISPONIBLE:
        enlace_ble = EnlaceBLE(ble_datos, ble_estado_cambiado)

    refrescar_modal_horarios()
    registrar_notificacion("Listo. Ingresa la IP y pulsa Conectar.", "info")
    threading.Thread(target=bucle_comunicacion, daemon=True).start()


ft.run(main)
