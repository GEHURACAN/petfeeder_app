# 📖 Instrucciones de Instalación, Configuración y Uso — PetFeeder

Esta guía detalla el procedimiento completo para cargar el firmware en el microcontrolador **ESP32**, instalar la aplicación móvil en **Android** y establecer la vinculación inalámbrica mediante **Wi-Fi** o **Bluetooth Low Energy (BLE)**.

---

## 1. Configuración y Carga del Firmware en el ESP32 (Thonny)

1. **Descarga el código del microcontrolador:** Abre el archivo `esp32/main.py` de este repositorio y cópialo en tu computadora.
2. **Prepara el entorno en Thonny:**
   * Conecta la placa **ESP32** a tu computadora mediante un cable USB de datos.
   * Abre **Thonny IDE**, ve a la esquina inferior derecha y selecciona el intérprete **MicroPython (ESP32)** junto con el puerto serial correspondiente.
3. **Configura tus credenciales Wi-Fi:**
   * En las líneas 13 y 14 de `esp32/main.py`, sustituye los valores por el nombre y contraseña de tu red Wi-Fi (debe ser una red de **2.4 GHz**, ya que el ESP32 no detecta redes de 5 GHz):
     ```python
     WIFI_SSID = "NOMBRE_DE_TU_WIFI"
     WIFI_PASS = "CONTRASENA_DE_TU_WIFI"
     ```
4. **Guarda el programa en la memoria del ESP32:**
   * Presiona **Archivo → Guardar como...** (`Ctrl + S`) y elige **Dispositivo MicroPython**.
   * Guárdalo exactamente con el nombre **`main.py`** para que el programa arranque automáticamente cada vez que energices el comedero.
5. **Verifica el arranque y obtén la IP:**
   * Presiona el botón verde **Ejecutar** (`F5`) o el botón físico `EN` / `RST` del ESP32.
   * Revisa la consola inferior (*Shell*) de Thonny:
     * Si conectó al Wi-Fi, imprimirá: `Wi-Fi listo. IP del ESP32: 192.168.x.x` (anota esta dirección IP).
     * Si no hay red Wi-Fi disponible, imprimirá: `Sin Wi-Fi disponible. Operando en modo Bluetooth BLE.`

---

## 2. Descarga e Instalación de la App en Android

1. **Accede a la compilación más reciente:**
   * Dentro de este repositorio en GitHub, entra a la pestaña **Actions** en el menú superior.
   * Selecciona la ejecución más reciente del flujo **Compilar APK PetFeeder** que tenga el ícono verde (`✓`).
2. **Descarga el instalador:**
   * Desplázate hasta la sección **Artifacts** en la parte inferior de la página *Summary* y haz clic en **`PetFeeder-APK`** para descargar el archivo comprimido `PetFeeder-APK.zip`.
3. **Instala en tu teléfono Android:**
   * Descomprime el `.zip` para obtener el archivo **`app-release.apk`**.
   * Transfiérelo a tu teléfono Android, ábrelo y selecciona **Instalar** (habilita *Instalar aplicaciones de orígenes desconocidos* si el sistema lo solicita).

---

## 3. Vinculación entre la App y el ESP32

### Opción A: Conexión por Wi-Fi Local (Modo Principal)
1. Asegúrate de que tu teléfono Android y el ESP32 estén conectados a la **misma red Wi-Fi** (o al hotspot portátil del celular).
2. Abre la app **PetFeeder** en tu teléfono y concede los permisos solicitados.
3. Verifica que el selector superior esté en **`Wi-Fi → BLE`**.
4. Escribe en el campo **IP del ESP32** la dirección obtenida en el paso 1 (ejemplo: `192.168.1.85`) y presiona **`Conectar`**.
5. El indicador superior cambiará a **`● Conectado (Wi-Fi)`** en verde y ambos cilindros comenzarán a actualizarse cada segundo.

### Opción B: Conexión por Bluetooth BLE (Respaldo sin Internet)
> **Nota importante:** No emparejes el ESP32 desde los ajustes de Bluetooth de Android; la vinculación se realiza directamente desde la aplicación.

1. Enciende en tu teléfono Android tanto el **Bluetooth** como la **Ubicación (GPS)** desde el panel de ajustes rápidos.
2. Abre la app **PetFeeder** y acepta los permisos de **Dispositivos cercanos** y **Ubicación**.
3. Cambia el selector superior de `Wi-Fi → BLE` a **`Solo BLE`** (o deja `Wi-Fi → BLE` para que entre automáticamente tras dos intentos fallidos de Wi-Fi).
4. Presiona **`Conectar`**. En unos segundos la app detectará **`PetFeeder_BLE`** y el estado superior cambiará a **`● Conectado (BLE)`** en color azul.

---

## 4. Operación Básica del Dispensador

* **Servir manualmente:** Presiona **`🥣 Servir`** para abrir la compuerta durante 1.5 segundos (se bloqueará automáticamente si el plato ya tiene $\ge 25\%$ de alimento).
* **Programar horarios:** Toca **`🕒 Progr. Manual`** para agregar o eliminar horas de dispensado automático en formato `HH:MM`.
* **Activar / Desactivar sistema:** Usa el interruptor superior para pausar o reanudar las dispensaciones programadas y manuales.
