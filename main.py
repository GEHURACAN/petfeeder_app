import flet as ft
import requests
import threading
import time
import subprocess
import sys
from datetime import datetime

try:
    from plyer import notification as nativo_notif
except ImportError:
    nativo_notif = None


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


def main(page: ft.Page):
    page.title = "PetFeeder Wi-Fi"
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = "#121212"
    page.padding = 0
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER
    page.scroll = ft.ScrollMode.ADAPTIVE

    # =========================================================
    # CALIBRACIÓN DE LOS 2 SENSORES ULTRASÓNICOS (en cm)
    # =========================================================
    TOLVA_VACIA_CM = 25.0
    TOLVA_LLENA_CM = 3.0

    PLATO_VACIO_CM = 15.0
    PLATO_LLENO_CM = 4.0
    UMBRAL_OMITIR_PORCENTAJE = 25.0

    estado = {
        "conectado": False,
        "ip": "192.168.1.85",
        "activo": True,
        "horarios": ["09:00", "13:00", "17:00"],
        "ejecutando": True,
        "dist_plato_cm": PLATO_VACIO_CM,
        "dist_plato_anterior_cm": PLATO_VACIO_CM,
        "porcentaje_plato": 0.0,
        "nivel_inicio_porcion": 0.0,
        "ultima_porcion_pct": 0.0,
        "dispensando": False,
        "ultimo_minuto_ejecutado": "",
        "alerta_tolva_enviada": False,
        "notificaciones": [],
    }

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
        txt_pct = ft.Text(
            "0 %",
            size=18,
            weight=ft.FontWeight.BOLD,
            color="white",
        )
        # Tapa superior del cilindro (efecto 3D)
        tapa_superior = ft.Container(
            width=ANCHO_CILINDRO,
            height=14,
            bgcolor="#3a3f4b",
            border=ft.Border.all(1.5, "#626a7d"),
            border_radius=ft.BorderRadius.all(45),
        )
        # Cuerpo del cilindro con Stack (fondo + líquido desde abajo + reflejo + texto)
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
                    # Líquido/croquetas alineado al fondo
                    ft.Container(
                        alignment=ft.Alignment.BOTTOM_CENTER,
                        content=relleno,
                    ),
                    # Reflejo vertical sutil para dar volumen cilíndrico
                    ft.Container(
                        left=10,
                        top=6,
                        bottom=6,
                        width=10,
                        bgcolor="#18ffffff",
                        border_radius=8,
                    ),
                    # Porcentaje centrado en medio del cilindro
                    ft.Container(
                        alignment=ft.Alignment.CENTER,
                        content=txt_pct,
                    ),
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

    def registrar_notificacion(mensaje: str, tipo: str = "info", externa: bool = False, titulo_ext: str = "PetFeeder"):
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
        page.update()

    # =========================================================
    # 1. CABECERA Y CONEXIÓN WI-FI (CENTRADA)
    # =========================================================
    txt_conexion = ft.Text("● Desconectado", color="#ff5555", weight=ft.FontWeight.BOLD, size=13)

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

    def alternar_conexion(e):
        if not estado["conectado"]:
            ip = input_ip.value.strip()
            if not ip:
                registrar_notificacion("Ingresa la dirección IP del ESP32.", "error")
                return
            estado["ip"] = ip
            estado["conectado"] = True
            btn_conectar.content = "Desconectar"
            btn_conectar.bgcolor = "#dc3545"
            txt_conexion.value = "● Conectado"
            txt_conexion.color = "#50fa7b"
            registrar_notificacion(f"Conectado por Wi-Fi a {ip}", "ok", externa=True, titulo_ext="PetFeeder Conectado")
        else:
            estado["conectado"] = False
            btn_conectar.content = "Conectar"
            btn_conectar.bgcolor = "#1f6aa5"
            txt_conexion.value = "● Desconectado"
            txt_conexion.color = "#ff5555"
            registrar_notificacion("Desconectado del ESP32.", "error")
        page.update()

    btn_conectar = ft.Button(
        content="Conectar",
        bgcolor="#1f6aa5",
        color="white",
        height=46,
        on_click=alternar_conexion,
    )

    wifi_bar = ft.Row(
        alignment=ft.MainAxisAlignment.CENTER,
        vertical_alignment=ft.CrossAxisAlignment.CENTER,
        controls=[input_ip, btn_conectar],
    )

    # =========================================================
    # 2. PANEL DE SENSORES CON CILINDROS GEMELOS CENTRADOS
    # =========================================================
    txt_estado_sis = ft.Text("Activo", color="#50fa7b", weight=ft.FontWeight.BOLD, size=14)

    def cambiar_estado_sistema(e):
        estado["activo"] = switch_activo.value
        txt_estado_sis.value = "Activo" if switch_activo.value else "Desactivado"
        txt_estado_sis.color = "#50fa7b" if switch_activo.value else "#ff5555"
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

    # Crear los dos cilindros visuales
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

    panel_sensores = ft.Container(
        bgcolor="#1e1e1e",
        border_radius=12,
        padding=14,
        content=ft.Column(
            spacing=10,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                # Fila Estado
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("Estado del sistema:", size=13, color="#bbbbbb"),
                        ft.Row(spacing=6, controls=[txt_estado_sis, switch_activo]),
                    ],
                ),
                # Programación centrada
                ft.Column(
                    spacing=2,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    controls=[
                        ft.Text("Programación activa (H-H):", size=12, color="#aaaaaa"),
                        txt_prog_activa,
                    ],
                ),

                ft.Divider(height=1, color="#333333"),

                # LOS DOS CILINDROS LADO A LADO BIEN CENTRADOS
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_EVENLY,
                    vertical_alignment=ft.CrossAxisAlignment.START,
                    controls=[
                        # Columna Cilindro 1: Plato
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
                        # Columna Cilindro 2: Contenedor / Tolva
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

                # Resumen de porción y flujo centrado debajo de ambos cilindros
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

    def agregar_hora(e):
        nueva = input_nueva_hora.value.strip()
        if len(nueva) == 5 and ":" in nueva:
            hh, mm = nueva.split(":")
            if hh.isdigit() and mm.isdigit() and 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59:
                if nueva not in estado["horarios"]:
                    estado["horarios"].append(nueva)
                    estado["horarios"].sort()
                    input_nueva_hora.value = ""
                    refrescar_modal_horarios()
                    sincronizar_horarios()
                    page.update()
                    return
        registrar_notificacion("Formato inválido. Usa HH:MM (ej. 09:00)", "alerta")

    def eliminar_hora(hora):
        if hora in estado["horarios"]:
            estado["horarios"].remove(hora)
            refrescar_modal_horarios()
            sincronizar_horarios()
            page.update()

    def sincronizar_horarios():
        texto = "  |  ".join(estado["horarios"]) if estado["horarios"] else "Sin horarios"
        txt_prog_activa.value = texto
        registrar_notificacion(f"Horarios actualizados: {texto}", "info")
        enviar_comando({"comando": "ACTUALIZAR_HORARIOS", "horas": estado["horarios"]})

    modal_horarios = ft.AlertDialog(
        title=ft.Text("Programación (H-H)", text_align=ft.TextAlign.CENTER),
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
            "PetFeeder — Dispensador Inteligente Wi-Fi:\n\n"
            "• Cilindro Contenedor: Mide con sensor ultrasónico cuánta comida queda almacenada.\n"
            "• Cilindro Plato: Detecta si ya hay croquetas en el plato.\n"
            "• Protección automática: Si el plato tiene >= 25% de alimento, omite el llenado "
            "(manual o programado) y envía una notificación con el motivo.",
            text_align=ft.TextAlign.LEFT,
        ),
        actions=[ft.TextButton("Entendido", on_click=lambda e: page.pop_dialog())],
    )

    # =========================================================
    # 4. BOTONES DE CONTROL CENTRADOS
    # =========================================================
    def intentar_dispensar(origen: str = "manual"):
        if estado["porcentaje_plato"] >= UMBRAL_OMITIR_PORCENTAJE:
            razon = (
                f"Llenado omitido ({origen}): El plato aún tiene {estado['porcentaje_plato']:.0f}% "
                f"de alimento ({estado['dist_plato_cm']:.1f} cm). No se accionó el motor."
            )
            registrar_notificacion(
                razon,
                "alerta",
                externa=True,
                titulo_ext="⛔ Llenado Omitido",
            )
            return

        if not estado["activo"]:
            registrar_notificacion("El sistema está desactivado. Actívalo para servir.", "alerta")
            return

        estado["nivel_inicio_porcion"] = estado["porcentaje_plato"]
        estado["dispensando"] = True
        registrar_notificacion(
            f"▶ Orden ({origen}): Plato vacío ({estado['porcentaje_plato']:.0f}%). Abriendo compuerta...",
            "ok",
            externa=True,
            titulo_ext="Sirviendo Croquetas",
        )
        enviar_comando({"comando": "SERVIR_MANUAL", "distancia_objetivo_cm": PLATO_LLENO_CM})

    btn_servir = ft.Button(
        content=ft.Text("🥣 Servir", size=13, weight=ft.FontWeight.BOLD, text_align=ft.TextAlign.CENTER),
        expand=True,
        height=48,
        bgcolor="#28a745",
        color="white",
        on_click=lambda e: intentar_dispensar("botón Servir"),
    )

    botones_accion = ft.Column(
        spacing=10,
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        controls=[
            ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=10,
                controls=[
                    ft.Button(
                        content=ft.Text("🕒 Progr. Manual", size=13, weight=ft.FontWeight.BOLD, text_align=ft.TextAlign.CENTER),
                        expand=True,
                        height=48,
                        bgcolor="#2b2d42",
                        color="white",
                        on_click=lambda e: (refrescar_modal_horarios(), page.show_dialog(modal_horarios)),
                    ),
                    btn_servir,
                ],
            ),
            ft.Row(
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=10,
                controls=[
                    ft.OutlinedButton(
                        content=ft.Text("❗ Qué es / Info", size=13, text_align=ft.TextAlign.CENTER),
                        expand=True,
                        height=44,
                        on_click=lambda e: page.show_dialog(modal_info),
                    ),
                    ft.OutlinedButton(
                        content=ft.Text("Salir", size=13, color="#ff5555", text_align=ft.TextAlign.CENTER),
                        expand=True,
                        height=44,
                        on_click=lambda e: page.window.close(),
                    ),
                ],
            ),
        ],
    )

    # =========================================================
    # 5. AVISO EN TIEMPO REAL E HISTORIAL DE NOTIFICACIONES
    # =========================================================
    txt_aviso_principal = ft.Text(
        "Conecta el ESP32 por Wi-Fi para monitorear ambos sensores.",
        color="#f1fa8c",
        weight=ft.FontWeight.BOLD,
        size=13,
        text_align=ft.TextAlign.CENTER,
    )

    panel_notificaciones = ft.Container(
        bgcolor="#1e2229",
        border_radius=12,
        padding=12,
        content=ft.Column(
            spacing=8,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text("🔔 NOTIFICACIONES EN TIEMPO REAL", size=11, color="#888888", weight=ft.FontWeight.BOLD),
                        ft.TextButton(
                            "Limpiar",
                            on_click=lambda e: (estado["notificaciones"].clear(), lista_notif_col.controls.clear(), page.update()),
                        ),
                    ],
                ),
                txt_aviso_principal,
                ft.Container(
                    height=100,
                    content=ft.Column([lista_notif_col], scroll=ft.ScrollMode.AUTO),
                ),
            ],
        ),
    )

    # =========================================================
    # COMUNICACIÓN WI-FI Y ACTUALIZACIÓN DE CILINDROS
    # =========================================================
    def enviar_comando(payload: dict):
        if not estado["conectado"]:
            registrar_notificacion("Conecta primero al ESP32 por Wi-Fi.", "alerta")
            return

        def _post():
            try:
                requests.post(f"http://{estado['ip']}/comando", json=payload, timeout=2)
            except Exception:
                registrar_notificacion("Error de red al enviar comando al ESP32.", "error")

        threading.Thread(target=_post, daemon=True).start()

    def actualizar_datos_sensores(datos: dict):
        dist_tolva = float(datos.get("distancia_tolva_cm", TOLVA_VACIA_CM))
        dist_plato = float(datos.get("distancia_plato_cm", PLATO_VACIO_CM))

        # 1. Actualizar Cilindro del PLATO
        estado["dist_plato_anterior_cm"] = estado["dist_plato_cm"]
        estado["dist_plato_cm"] = dist_plato

        rango_plato = PLATO_VACIO_CM - PLATO_LLENO_CM
        pct_plato = max(0.0, min(100.0, ((PLATO_VACIO_CM - dist_plato) / rango_plato) * 100.0))
        estado["porcentaje_plato"] = pct_plato

        txt_dist_plato.value = f"Distancia: {dist_plato:.1f} cm"
        color_plato = "#ffb86c" if pct_plato >= UMBRAL_OMITIR_PORCENTAJE else "#50fa7b"
        actualizar_cilindro(relleno_plato, txt_pct_plato, pct_plato, color_plato)

        # 2. Flujo de croquetas
        reduccion_distancia = estado["dist_plato_anterior_cm"] - dist_plato
        if reduccion_distancia >= 0.4:
            txt_flujo_croquetas.value = "● Vaciando croquetas al plato..."
            txt_flujo_croquetas.color = "#50fa7b"
            incremento = max(0.0, pct_plato - estado["nivel_inicio_porcion"])
            estado["ultima_porcion_pct"] = incremento
            txt_porcion_servida.value = f"Porción servida actual: +{incremento:.0f} % de plato"
        else:
            txt_flujo_croquetas.value = "● Sin vaciado (Flujo detenido)"
            txt_flujo_croquetas.color = "#aaaaaa"
            if estado["dispensando"]:
                estado["dispensando"] = False
                registrar_notificacion(
                    f"✅ Llenado completado. Plato al {pct_plato:.0f}% (+{estado['ultima_porcion_pct']:.0f}% servido).",
                    "ok",
                    externa=True,
                    titulo_ext="Plato Llenado",
                )

        # 3. Botón Servir dinámico
        if pct_plato >= UMBRAL_OMITIR_PORCENTAJE:
            btn_servir.content = ft.Text(f"⛔ Plato al {pct_plato:.0f}%", size=13, weight=ft.FontWeight.BOLD, text_align=ft.TextAlign.CENTER)
            btn_servir.bgcolor = "#5a6268"
        else:
            btn_servir.content = ft.Text("🥣 Servir", size=13, weight=ft.FontWeight.BOLD, text_align=ft.TextAlign.CENTER)
            btn_servir.bgcolor = "#28a745"

        # 4. Actualizar Cilindro del CONTENEDOR / TOLVA
        rango_tolva = TOLVA_VACIA_CM - TOLVA_LLENA_CM
        pct_tolva = max(0.0, min(100.0, ((TOLVA_VACIA_CM - dist_tolva) / rango_tolva) * 100.0))

        txt_dist_tolva.value = f"Distancia: {dist_tolva:.1f} cm"
        color_tolva = "#ff5555" if pct_tolva <= 20.0 else "#bd93f9"
        actualizar_cilindro(relleno_tolva, txt_pct_tolva, pct_tolva, color_tolva)

        if pct_tolva <= 20.0:
            if not estado["alerta_tolva_enviada"]:
                estado["alerta_tolva_enviada"] = True
                registrar_notificacion(
                    f"⚠️ Contenedor bajo ({pct_tolva:.0f}%). Rellena croquetas.",
                    "alerta",
                    externa=True,
                    titulo_ext="Alerta de Tolva Vacía",
                )
        else:
            estado["alerta_tolva_enviada"] = False

        page.update()

    def bucle_segundo_plano():
        while estado["ejecutando"]:
            ahora_hm = datetime.now().strftime("%H:%M")
            if (
                estado["conectado"]
                and estado["activo"]
                and ahora_hm in estado["horarios"]
                and estado["ultimo_minuto_ejecutado"] != ahora_hm
            ):
                estado["ultimo_minuto_ejecutado"] = ahora_hm
                intentar_dispensar(f"horario {ahora_hm}")

            if estado["conectado"]:
                try:
                    resp = requests.get(f"http://{estado['ip']}/estado", timeout=2)
                    if resp.status_code == 200:
                        actualizar_datos_sensores(resp.json())
                except Exception:
                    registrar_notificacion("Buscando respuesta del ESP32 por Wi-Fi...", "alerta")

            time.sleep(1.0)

    threading.Thread(target=bucle_segundo_plano, daemon=True).start()

    # Contenedor principal centrado con SafeArea para respetar la barra superior del celular
    contenedor_principal = ft.SafeArea(
        content=ft.Container(
            width=420,
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            content=ft.Column(
                spacing=12,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                controls=[
                    header,
                    wifi_bar,
                    panel_sensores,
                    botones_accion,
                    panel_notificaciones,
                ],
            ),
        )
    )

    page.add(contenedor_principal)


ft.run(main)