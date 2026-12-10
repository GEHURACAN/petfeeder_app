from machine import Pin, PWM, RTC, time_pulse_us
import network
import socket
import ubluetooth
import ujson
import time

try:
    import ntptime
except ImportError:
    ntptime = None

# ==========================================
# 1. CONFIGURACIÓN WI-FI, BLUETOOTH Y HORA
# ==========================================
WIFI_SSID = "NOMBRE_DE_TU_WIFI"
WIFI_PASS = "CONTRASENA_DE_TU_WIFI"
NOMBRE_BLE = "PetFeeder_BLE"
ZONA_HORARIA_H = -6          # CDMX (sin horario de verano desde 2022)
ARCHIVO_CONFIG = "config.json"

# ==========================================
# 2. PINES Y CALIBRACIÓN DE LA MAQUETA
# ==========================================
TRIG_ALMACEN = Pin(27, Pin.OUT)
ECHO_ALMACEN = Pin(26, Pin.IN)

TRIG_PLATO = Pin(25, Pin.OUT)
ECHO_PLATO = Pin(33, Pin.IN)

servo = PWM(Pin(32), freq=50)

DIST_ALMACEN_VACIO = 10.0
DIST_MAX_ALMACEN = 50.0

DIST_PLATO_VACIO = 5.5
DIST_PLATO_LLENO = 4.5
DIST_MAX_PLATO = 9.0
UMBRAL_OMITIR_PCT = 25.0

ANGULO_CERRADO = 0
ANGULO_ABIERTO = 60
VELOCIDAD_MS = 22            # ms por grado de movimiento del servo
SEGUNDOS_MIN = 0.5
SEGUNDOS_MAX = 5.0
ESPERA_ASENTADO_MS = 1500    # deja caer las croquetas antes de medir la porción
BLOQUEAR_SI_ALMACEN_VACIO = False

estado = {
    "activo": True,
    "horarios": ["09:00", "13:00", "17:00"],
    "segundos": 1.5,
    "tolva_cm": DIST_ALMACEN_VACIO,
    "plato_cm": DIST_PLATO_VACIO,
    "hora_valida": False,
}

# Último evento ocurrido; la app lo detecta porque cambia el id
evento = {"id": 0}

# Máquina de estados del servido: REPOSO -> ABRIENDO -> ABIERTO -> CERRANDO -> ASENTANDO -> REPOSO
disp = {
    "fase": "REPOSO",
    "origen": "",
    "segundos": 1.5,
    "t0": 0,
    "pct_antes": 0.0,
    "motivo_cierre": "",
}


# ==========================================
# 3. UTILIDADES Y PERSISTENCIA
# ==========================================
def hora_valida_txt(h):
    if not isinstance(h, str) or len(h) != 5 or h[2] != ":":
        return False
    hh, mm = h[:2], h[3:]
    if not (hh.isdigit() and mm.isdigit()):
        return False
    return 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59


def limitar_segundos(valor):
    try:
        s = float(valor)
    except (TypeError, ValueError):
        return estado["segundos"]
    return round(max(SEGUNDOS_MIN, min(SEGUNDOS_MAX, s)), 1)


def pct_entre(d, vacio, lleno):
    if vacio == lleno:
        return 0.0
    p = (vacio - d) / (vacio - lleno) * 100.0
    return max(0.0, min(100.0, p))


def pct_plato():
    return pct_entre(estado["plato_cm"], DIST_PLATO_VACIO, DIST_PLATO_LLENO)


def hora_texto():
    if not estado["hora_valida"]:
        return "--:--"
    t = time.localtime()
    return "%02d:%02d" % (t[3], t[4])


def cargar_config():
    try:
        with open(ARCHIVO_CONFIG) as f:
            cfg = ujson.load(f)
        estado["activo"] = bool(cfg.get("activo", True))
        horas = cfg.get("horarios")
        if isinstance(horas, list):
            estado["horarios"] = sorted(set(h for h in horas if hora_valida_txt(h)))
        estado["segundos"] = limitar_segundos(cfg.get("segundos", 1.5))
        print("Configuración cargada:", estado["horarios"], estado["segundos"], "s")
    except (OSError, ValueError):
        print("Sin config.json, usando valores por defecto.")


def guardar_config():
    try:
        with open(ARCHIVO_CONFIG, "w") as f:
            ujson.dump({
                "activo": estado["activo"],
                "horarios": estado["horarios"],
                "segundos": estado["segundos"],
            }, f)
    except OSError as e:
        print("No se pudo guardar config:", e)


def emitir_evento(tipo, origen, **extra):
    nuevo = {"id": evento["id"] + 1, "tipo": tipo, "origen": origen, "hora": hora_texto()}
    nuevo.update(extra)
    evento.clear()
    evento.update(nuevo)
    print("Evento:", evento)


# ==========================================
# 4. HORA (NTP O DESDE LA APP)
# ==========================================
def fijar_hora_local(t):
    """t = (año, mes, día, hora, minuto, segundo) en hora local. El RTC guarda hora local."""
    y, m, d, h, mi, s = t
    dia_semana = time.localtime(time.mktime((y, m, d, 0, 0, 0, 0, 0)))[6]
    RTC().datetime((y, m, d, dia_semana, h, mi, s, 0))
    estado["hora_valida"] = True
    print("Hora fijada:", hora_texto())


def sincronizar_ntp():
    if ntptime is None:
        return False
    try:
        ntptime.settime()  # deja el RTC en UTC
        t = time.localtime(time.time() + ZONA_HORARIA_H * 3600)
        fijar_hora_local(t[0:6])
        print("Hora sincronizada por NTP.")
        return True
    except Exception as e:
        print("NTP falló:", e)
        return False


# Tras un soft-reset el RTC conserva la hora
if time.localtime()[0] >= 2025:
    estado["hora_valida"] = True


# ==========================================
# 5. SERVO NO BLOQUEANTE Y SENSORES
# ==========================================
servo_actual = ANGULO_CERRADO
servo_objetivo = ANGULO_CERRADO
servo_ultimo_paso = 0


def aplicar_pulso(angulo):
    pulso_us = 500 + (angulo / 180.0) * 2000
    duty = int((pulso_us / 20000.0) * 65535)
    servo.duty_u16(duty)


def mover_a(angulo):
    global servo_objetivo
    servo_objetivo = max(0, min(180, angulo))


def actualizar_servo(ahora):
    """Avanza un grado si ya pasó VELOCIDAD_MS. Devuelve True cuando llegó al objetivo."""
    global servo_actual, servo_ultimo_paso
    if servo_actual == servo_objetivo:
        return True
    if time.ticks_diff(ahora, servo_ultimo_paso) < VELOCIDAD_MS:
        return False
    servo_ultimo_paso = ahora
    servo_actual += 1 if servo_objetivo > servo_actual else -1
    aplicar_pulso(servo_actual)
    return servo_actual == servo_objetivo


def medir_una_vez(trig, echo):
    trig.value(0)
    time.sleep_us(5)
    trig.value(1)
    time.sleep_us(10)
    trig.value(0)

    duracion = time_pulse_us(echo, 1, 30000)
    if duracion < 0:
        return None
    return (duracion * 0.0343) / 2.0


def medir_distancia_cm(trig, echo, dist_max, muestras=5):
    lecturas = []
    for _ in range(muestras):
        d = medir_una_vez(trig, echo)
        if d is not None and 2.0 <= d <= dist_max:
            lecturas.append(d)
        time.sleep_ms(30)

    if len(lecturas) < (muestras // 2) + 1:
        return None

    lecturas.sort()
    return lecturas[len(lecturas) // 2]


# ==========================================
# 6. LÓGICA DE SERVIDO Y HORARIOS
# ==========================================
def solicitar_servido(origen, segundos=None):
    if disp["fase"] != "REPOSO":
        emitir_evento("ocupado", origen)
        return
    if not estado["activo"]:
        emitir_evento("ignorado", origen)
        return
    if BLOQUEAR_SI_ALMACEN_VACIO and estado["tolva_cm"] >= DIST_ALMACEN_VACIO:
        emitir_evento("bloqueado", origen)
        return

    pct = pct_plato()
    if pct >= UMBRAL_OMITIR_PCT:
        emitir_evento("omitido", origen, plato_pct=round(pct))
        return

    disp["fase"] = "ABRIENDO"
    disp["origen"] = origen
    disp["segundos"] = limitar_segundos(estado["segundos"] if segundos is None else segundos)
    disp["pct_antes"] = pct
    disp["motivo_cierre"] = ""
    print("Abriendo compuerta (%s, %.1f s)..." % (origen, disp["segundos"]))
    mover_a(ANGULO_ABIERTO)


def cerrar(motivo):
    disp["fase"] = "CERRANDO"
    disp["motivo_cierre"] = motivo
    print("Cerrando compuerta:", motivo)
    mover_a(ANGULO_CERRADO)


def actualizar_dispensado(ahora):
    fase = disp["fase"]
    if fase == "REPOSO":
        return

    llego = actualizar_servo(ahora)

    if fase == "ABRIENDO" and llego:
        disp["fase"] = "ABIERTO"
        disp["t0"] = ahora
    elif fase == "ABIERTO":
        if time.ticks_diff(ahora, disp["t0"]) >= int(disp["segundos"] * 1000):
            cerrar("tiempo")
    elif fase == "CERRANDO" and llego:
        disp["fase"] = "ASENTANDO"
        disp["t0"] = ahora
    elif fase == "ASENTANDO" and time.ticks_diff(ahora, disp["t0"]) >= ESPERA_ASENTADO_MS:
        d = medir_distancia_cm(TRIG_PLATO, ECHO_PLATO, DIST_MAX_PLATO)
        if d is not None:
            estado["plato_cm"] = round(d, 1)
        emitir_evento(
            "servido",
            disp["origen"],
            segundos=disp["segundos"],
            plato_antes=round(disp["pct_antes"]),
            plato_despues=round(pct_plato()),
            cierre=disp["motivo_cierre"],
        )
        disp["fase"] = "REPOSO"


ultimo_minuto = ""


def revisar_horarios():
    global ultimo_minuto
    if not estado["hora_valida"]:
        return
    t = time.localtime()
    hhmm = "%02d:%02d" % (t[3], t[4])
    clave = "%d-%d %s" % (t[1], t[2], hhmm)
    if hhmm in estado["horarios"] and clave != ultimo_minuto:
        ultimo_minuto = clave
        solicitar_servido("horario")


def procesar_comando(raw):
    try:
        data = ujson.loads(raw)
    except ValueError:
        print("JSON inválido:", raw)
        return False
    if not isinstance(data, dict):
        return False

    cmd = data.get("comando", "")
    if cmd == "SERVIR_MANUAL":
        solicitar_servido("manual", data.get("segundos"))
    elif cmd == "ESTADO_SISTEMA":
        estado["activo"] = bool(data.get("activo", True))
        if not estado["activo"] and disp["fase"] in ("ABRIENDO", "ABIERTO"):
            cerrar("desactivado")
        guardar_config()
        print("Estado sistema:", estado["activo"])
    elif cmd == "ACTUALIZAR_HORARIOS":
        horas = data.get("horas", [])
        if isinstance(horas, list):
            estado["horarios"] = sorted(set(h for h in horas if hora_valida_txt(h)))
            guardar_config()
            print("Horarios actualizados:", estado["horarios"])
    elif cmd == "CONFIGURAR":
        if "segundos" in data:
            estado["segundos"] = limitar_segundos(data["segundos"])
            guardar_config()
            print("Segundos por porción:", estado["segundos"])
    elif cmd == "SET_HORA":
        t = data.get("t")
        if isinstance(t, list) and len(t) >= 6:
            try:
                fijar_hora_local(tuple(int(x) for x in t[:6]))
            except (TypeError, ValueError, OSError) as e:
                print("Hora inválida:", e)
                return False
    else:
        print("Comando desconocido:", cmd)
        return False
    return True


def estado_json():
    return ujson.dumps({
        "distancia_tolva_cm": estado["tolva_cm"],
        "distancia_plato_cm": estado["plato_cm"],
        "activo": estado["activo"],
        "horarios": estado["horarios"],
        "segundos": estado["segundos"],
        "dispensando": disp["fase"] != "REPOSO",
        "fase": disp["fase"],
        "hora": hora_texto(),
        "hora_valida": estado["hora_valida"],
        "evento": evento,
    })


# ==========================================
# 7. BLUETOOTH LOW ENERGY (NORDIC UART)
#    Mensajes JSON terminados en "\n", en fragmentos de 20 bytes
# ==========================================
_IRQ_CENTRAL_CONNECT = 1
_IRQ_CENTRAL_DISCONNECT = 2
_IRQ_GATTS_WRITE = 3
TAM_FRAGMENTO = 20

UART_UUID = ubluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
UART_TX = (ubluetooth.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E"), ubluetooth.FLAG_NOTIFY)
UART_RX = (ubluetooth.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E"), ubluetooth.FLAG_WRITE)
UART_SERVICE = (UART_UUID, (UART_TX, UART_RX))


class PetFeederBLE:
    def __init__(self, name):
        self._ble = ubluetooth.BLE()
        self._ble.active(True)
        try:
            self._ble.config(mtu=256)
        except Exception:
            pass
        self._ble.irq(self._irq)
        ((self._tx_handle, self._rx_handle),) = self._ble.gatts_register_services((UART_SERVICE,))
        # Buffer grande y en modo "append": los fragmentos se acumulan hasta leerlos
        self._ble.gatts_set_buffer(self._rx_handle, 512, True)
        self._connections = set()
        self._rx_buf = b""
        self.pendientes = []
        self._payload = self._adv_payload(name)
        self._advertise()

    def _adv_payload(self, name):
        payload = bytearray(b"\x02\x01\x06")
        name_bytes = name.encode()
        payload += bytearray((len(name_bytes) + 1, 0x09)) + name_bytes
        return payload

    def _irq(self, event, data):
        # Solo se encolan comandos; se procesan en el bucle principal (nada de sleeps aquí)
        if event == _IRQ_CENTRAL_CONNECT:
            conn_handle, _, _ = data
            self._connections.add(conn_handle)
            print("App conectada por Bluetooth BLE")
        elif event == _IRQ_CENTRAL_DISCONNECT:
            conn_handle, _, _ = data
            self._connections.discard(conn_handle)
            self._rx_buf = b""
            self._advertise()
            print("App desconectada de BLE")
        elif event == _IRQ_GATTS_WRITE:
            conn_handle, value_handle = data
            if value_handle == self._rx_handle:
                self._rx_buf += self._ble.gatts_read(self._rx_handle)
                while b"\n" in self._rx_buf:
                    linea, self._rx_buf = self._rx_buf.split(b"\n", 1)
                    if linea.strip():
                        self.pendientes.append(linea.decode("utf-8"))
                if len(self._rx_buf) > 1024:
                    self._rx_buf = b""

    def _advertise(self):
        self._ble.gap_advertise(100_000, adv_data=self._payload)

    def conectado(self):
        return bool(self._connections)

    def enviar(self, texto):
        datos = (texto + "\n").encode("utf-8")
        for conn_handle in tuple(self._connections):
            for i in range(0, len(datos), TAM_FRAGMENTO):
                try:
                    self._ble.gatts_notify(conn_handle, self._tx_handle, datos[i:i + TAM_FRAGMENTO])
                except OSError:
                    break


# ==========================================
# 8. WI-FI CON RECONEXIÓN Y SERVIDOR HTTP
# ==========================================
wlan = network.WLAN(network.STA_IF)
wlan.active(True)
srv = None
ntp_ok = False
ultimo_intento_wifi = time.ticks_add(time.ticks_ms(), -30000)
ultimo_intento_ntp = time.ticks_add(time.ticks_ms(), -600000)


def iniciar_servidor():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", 80))
    s.listen(2)
    s.setblocking(False)
    return s


def gestionar_wifi(ahora):
    global srv, ntp_ok, ultimo_intento_wifi, ultimo_intento_ntp
    if wlan.isconnected():
        if srv is None:
            print("Wi-Fi listo. IP del ESP32:", wlan.ifconfig()[0])
            srv = iniciar_servidor()
        if not ntp_ok and time.ticks_diff(ahora, ultimo_intento_ntp) >= 600000:
            ultimo_intento_ntp = ahora
            ntp_ok = sincronizar_ntp()
        return

    if srv is not None:
        print("Wi-Fi perdido. Sigue disponible BLE.")
        try:
            srv.close()
        except OSError:
            pass
        srv = None

    if time.ticks_diff(ahora, ultimo_intento_wifi) >= 30000:
        ultimo_intento_wifi = ahora
        try:
            wlan.connect(WIFI_SSID, WIFI_PASS)  # no bloquea; se revisa en las siguientes vueltas
        except OSError:
            pass


def responder(conn, codigo, cuerpo):
    textos = {200: "OK", 400: "Bad Request", 404: "Not Found"}
    datos = cuerpo.encode("utf-8")
    cabecera = (
        "HTTP/1.1 %d %s\r\nContent-Type: application/json\r\n"
        "Content-Length: %d\r\nConnection: close\r\n\r\n"
    ) % (codigo, textos.get(codigo, "OK"), len(datos))
    conn.sendall(cabecera.encode("utf-8") + datos)


def atender_http():
    try:
        conn, _ = srv.accept()
    except OSError:
        return

    try:
        conn.settimeout(2)
        datos = b""
        while b"\r\n\r\n" not in datos and len(datos) < 2048:
            parte = conn.recv(512)
            if not parte:
                break
            datos += parte

        sep = datos.find(b"\r\n\r\n")
        if sep < 0:
            return

        cabecera = datos[:sep].decode("utf-8")
        cuerpo = datos[sep + 4:]

        largo = 0
        for linea in cabecera.split("\r\n")[1:]:
            if linea.lower().startswith("content-length:"):
                largo = int(linea.split(":", 1)[1].strip())

        while len(cuerpo) < largo <= 2048:
            parte = conn.recv(512)
            if not parte:
                break
            cuerpo += parte

        primera = cabecera.split("\r\n", 1)[0]
        if primera.startswith("GET /estado"):
            responder(conn, 200, estado_json())
        elif primera.startswith("POST /comando"):
            ok = procesar_comando(cuerpo.decode("utf-8"))
            responder(conn, 200 if ok else 400, '{"ok":true}' if ok else '{"ok":false}')
        else:
            responder(conn, 404, '{"error":"ruta"}')
    except Exception as e:
        print("Error HTTP:", e)
    finally:
        conn.close()


# ==========================================
# 9. ARRANQUE Y BUCLE PRINCIPAL
# ==========================================
cargar_config()
TRIG_ALMACEN.value(0)
TRIG_PLATO.value(0)
aplicar_pulso(ANGULO_CERRADO)
time.sleep(0.5)

ble = PetFeederBLE(NOMBRE_BLE)

ultimo_muestreo = 0
ultimo_chequeo_plato = 0
ultimo_envio_ble = 0

try:
    while True:
        ahora = time.ticks_ms()

        gestionar_wifi(ahora)

        while ble.pendientes:
            procesar_comando(ble.pendientes.pop(0))

        actualizar_dispensado(ahora)
        fase = disp["fase"]

        if fase == "ABIERTO" and time.ticks_diff(ahora, ultimo_chequeo_plato) >= 300:
            # Seguridad: si el plato se llena antes de tiempo, cerrar
            ultimo_chequeo_plato = ahora
            d_pla = medir_distancia_cm(TRIG_PLATO, ECHO_PLATO, DIST_MAX_PLATO, muestras=3)
            if d_pla is not None:
                estado["plato_cm"] = round(d_pla, 1)
                if d_pla <= DIST_PLATO_LLENO:
                    cerrar("plato_lleno")

        elif fase == "REPOSO" and time.ticks_diff(ahora, ultimo_muestreo) >= 1000:
            ultimo_muestreo = ahora
            d_alm = medir_distancia_cm(TRIG_ALMACEN, ECHO_ALMACEN, DIST_MAX_ALMACEN)
            time.sleep_ms(60)
            d_pla = medir_distancia_cm(TRIG_PLATO, ECHO_PLATO, DIST_MAX_PLATO)
            if d_alm is not None:
                estado["tolva_cm"] = round(d_alm, 1)
            if d_pla is not None:
                estado["plato_cm"] = round(d_pla, 1)
            revisar_horarios()

        if ble.conectado() and time.ticks_diff(ahora, ultimo_envio_ble) >= 1000:
            ultimo_envio_ble = ahora
            ble.enviar(estado_json())

        if srv is not None:
            atender_http()

        time.sleep_ms(5)

except KeyboardInterrupt:
    aplicar_pulso(ANGULO_CERRADO)
    time.sleep(0.5)
    servo.deinit()
    if srv is not None:
        srv.close()
    print("Programa detenido.")
