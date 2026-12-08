from machine import Pin, PWM, time_pulse_us
import network
import socket
import ubluetooth
import ujson
import time

# ==========================================
# 1. CONFIGURACIÓN WI-FI Y BLUETOOTH
# ==========================================
WIFI_SSID = "NOMBRE_DE_TU_WIFI"
WIFI_PASS = "CONTRASENA_DE_TU_WIFI"
NOMBRE_BLE = "PetFeeder_BLE"

# ==========================================
# 2. PINES DE TU PROTOBOARD (Columna j)
# ==========================================
TRIG_ALMACEN = Pin(27, Pin.OUT)  # j6 (D27)
ECHO_ALMACEN = Pin(26, Pin.IN)   # j7 (D26)

TRIG_PLATO = Pin(25, Pin.OUT)    # j8 (D25)
ECHO_PLATO = Pin(33, Pin.IN)     # j9 (D33)

servo = PWM(Pin(32), freq=50)    # j10 (D32)

# ==========================================
# 3. UMBRALES Y AJUSTES DEL DISPENSADOR
# ==========================================
DIST_ALMACEN_VACIO = 15.0   # cm (igualar con TOLVA_VACIA_CM en la app)
DIST_PLATO_VACIO = 7.5      # cm (igualar con PLATO_VACIO_CM en la app)

ANGULO_CERRADO = 0
ANGULO_ABIERTO = 90
TIEMPO_APERTURA = 1.5
BLOQUEAR_SI_ALMACEN_VACIO = False

estado_sistema = {
    "activo": True,
    "horarios": ["09:00", "13:00", "17:00"],
    "distancia_tolva_cm": DIST_ALMACEN_VACIO,
    "distancia_plato_cm": DIST_PLATO_VACIO,
}


# ==========================================
# 4. FUNCIONES DE HARDWARE (DE TU COMPAÑERO)
# ==========================================
def mover_servo(angulo):
    angulo = max(0, min(180, angulo))
    pulso_us = 500 + (angulo / 180.0) * 2000
    duty = int((pulso_us / 20000.0) * 65535)
    servo.duty_u16(duty)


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


def medir_distancia_cm(trig, echo, muestras=5):
    lecturas = []
    for _ in range(muestras):
        d = medir_una_vez(trig, echo)
        if d is not None and 2.0 <= d <= 400.0:
            lecturas.append(d)
        time.sleep_ms(20)
    if not lecturas:
        return None
    lecturas.sort()
    return lecturas[len(lecturas) // 2]


def dispensar_comida():
    if not estado_sistema["activo"]:
        print("Orden ignorada: sistema desactivado desde la app.")
        return
    if BLOQUEAR_SI_ALMACEN_VACIO and estado_sistema["distancia_tolva_cm"] >= DIST_ALMACEN_VACIO:
        print("Motor detenido: almacen vacio.")
        return

    print("Abriendo compuerta...")
    mover_servo(ANGULO_ABIERTO)
    time.sleep(TIEMPO_APERTURA)
    print("Cerrando compuerta...")
    mover_servo(ANGULO_CERRADO)


def procesar_comando_json(raw_str):
    try:
        data = ujson.loads(raw_str)
        cmd = data.get("comando", "")
        if cmd == "SERVIR_MANUAL":
            dispensar_comida()
        elif cmd == "ESTADO_SISTEMA":
            estado_sistema["activo"] = bool(data.get("activo", True))
            print("Estado sistema:", estado_sistema["activo"])
        elif cmd == "ACTUALIZAR_HORARIOS":
            estado_sistema["horarios"] = data.get("horas", [])
            print("Horarios actualizados:", estado_sistema["horarios"])
    except Exception as e:
        print("Error procesando comando:", e)


# ==========================================
# 5. BLUETOOTH LOW ENERGY (NORDIC UART)
# ==========================================
_IRQ_CENTRAL_CONNECT = 1
_IRQ_CENTRAL_DISCONNECT = 2
_IRQ_GATTS_WRITE = 3

UART_UUID = ubluetooth.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
UART_TX = (ubluetooth.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E"), ubluetooth.FLAG_NOTIFY)
UART_RX = (ubluetooth.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E"), ubluetooth.FLAG_WRITE)
UART_SERVICE = (UART_UUID, (UART_TX, UART_RX))


class PetFeederBLE:
    def __init__(self, name):
        self._ble = ubluetooth.BLE()
        self._ble.active(True)
        self._ble.irq(self._irq)
        ((self._tx_handle, self._rx_handle),) = self._ble.gatts_register_services((UART_SERVICE,))
        self._connections = set()
        self._payload = self._adv_payload(name=name)
        self._advertise()

    def _adv_payload(self, name):
        payload = bytearray(b"\x02\x01\x06")
        name_bytes = name.encode()
        payload += bytearray((len(name_bytes) + 1, 0x09)) + name_bytes
        return payload

    def _irq(self, event, data):
        if event == _IRQ_CENTRAL_CONNECT:
            conn_handle, _, _ = data
            self._connections.add(conn_handle)
            print("App conectada por Bluetooth BLE")
        elif event == _IRQ_CENTRAL_DISCONNECT:
            conn_handle, _, _ = data
            self._connections.discard(conn_handle)
            self._advertise()
            print("App desconectada de BLE")
        elif event == _IRQ_GATTS_WRITE:
            conn_handle, value_handle = data
            if value_handle == self._rx_handle:
                msg = self._ble.gatts_read(self._rx_handle).decode("utf-8")
                procesar_comando_json(msg)

    def _advertise(self):
        self._ble.gap_advertise(100_000, adv_data=self._payload)

    def enviar_estado(self, json_str):
        for conn_handle in self._connections:
            try:
                self._ble.gatts_notify(conn_handle, self._tx_handle, json_str.encode("utf-8"))
            except Exception:
                pass


# ==========================================
# 6. CONEXIÓN WI-FI Y SERVIDOR HTTP
# ==========================================
def conectar_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        print("Conectando a Wi-Fi:", WIFI_SSID)
        wlan.connect(WIFI_SSID, WIFI_PASS)
        intentos = 0
        while not wlan.isconnected() and intentos < 15:
            time.sleep(1)
            intentos += 1
    if wlan.isconnected():
        ip = wlan.ifconfig()[0]
        print("Wi-Fi listo. IP del ESP32:", ip)
        return ip
    print("Sin Wi-Fi disponible. Operando en modo Bluetooth BLE.")
    return None


# ==========================================
# 7. BUCLE PRINCIPAL (SENSORES + WI-FI + BLE)
# ==========================================
TRIG_ALMACEN.value(0)
TRIG_PLATO.value(0)
mover_servo(ANGULO_CERRADO)

ble = PetFeederBLE(NOMBRE_BLE)
ip_local = conectar_wifi()

srv = None
if ip_local:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", 80))
    srv.listen(2)
    srv.settimeout(0.2)

ultimo_muestreo = 0

try:
    while True:
        ahora = time.ticks_ms()

        # Actualizar lecturas cada 1 segundo y notificar por BLE
        if time.ticks_diff(ahora, ultimo_muestreo) >= 1000:
            ultimo_muestreo = ahora
            d_alm = medir_distancia_cm(TRIG_ALMACEN, ECHO_ALMACEN)
            time.sleep_ms(40)
            d_pla = medir_distancia_cm(TRIG_PLATO, ECHO_PLATO)

            if d_alm is not None:
                estado_sistema["distancia_tolva_cm"] = round(d_alm, 1)
            if d_pla is not None:
                estado_sistema["distancia_plato_cm"] = round(d_pla, 1)

            payload_json = ujson.dumps({
                "distancia_tolva_cm": estado_sistema["distancia_tolva_cm"],
                "distancia_plato_cm": estado_sistema["distancia_plato_cm"],
            })
            ble.enviar_estado(payload_json)

        # Atender peticiones Wi-Fi HTTP si hay red
        if srv:
            try:
                conn, _ = srv.accept()
                req = conn.recv(1024).decode("utf-8")

                if "GET /estado" in req:
                    cuerpo = ujson.dumps({
                        "distancia_tolva_cm": estado_sistema["distancia_tolva_cm"],
                        "distancia_plato_cm": estado_sistema["distancia_plato_cm"],
                    })
                    resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n" + cuerpo
                    conn.send(resp.encode("utf-8"))

                elif "POST /comando" in req:
                    partes = req.split("\r\n\r\n", 1)
                    if len(partes) > 1:
                        procesar_comando_json(partes[1])
                    resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n\r\n{\"ok\":true}"
                    conn.send(resp.encode("utf-8"))

                conn.close()
            except OSError:
                pass  # Timeout normal de 0.2s para no bloquear el bucle

except KeyboardInterrupt:
    mover_servo(ANGULO_CERRADO)
    servo.deinit()
    if srv:
        srv.close()
    print("Programa detenido.")
