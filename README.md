# 🐾 PetFeeder — Dispensador Inteligente de Alimento (IoT Híbrido Wi-Fi / BLE)

Aplicación móvil multiplataforma desarrollada en **Python + Flet** para el monitoreo en tiempo real y control remoto de un dispensador automatizado de alimento para mascotas basado en el microcontrolador **ESP32 (MicroPython)**.

Cuenta con arquitectura de comunicación dual (**Wi-Fi HTTP REST** con respaldo automático por **Bluetooth Low Energy**) y flujo de compilación automatizada de `.apk` mediante **GitHub Actions**.

---

## ✨ Características Principales

* **Monitoreo Visual en Tiempo Real (Cilindros Gemelos):**
  * **🥣 Plato:** Calcula el porcentaje de croquetas disponibles (`7.5 cm` vacío a `4.0 cm` lleno) y mide el incremento servido por porción.
  * **📡 Contenedor (Tolva):** Monitorea el nivel almacenado (`15.0 cm` vacío a `3.0 cm` lleno) y envía alertas nativas cuando baja del **20 %**.
* **Protección Antidesbordamiento:** Bloquea automáticamente el dispensado (manual o programado) si el plato ya cuenta con $\ge 25\%$ de alimento.
* **Programación de Horarios (`HH:MM`):** Gestión dinámica de horas de alimentación sincronizadas con el ESP32 e interruptor maestro (`Activo / Desactivado`).
* **Conectividad Híbrida (`Wi-Fi → BLE`):**
  * **Modo Automático:** Opera por red Wi-Fi local y conmuta automáticamente a **Bluetooth BLE (`PetFeeder_BLE`)** si se pierde la señal tras dos intentos fallidos.
  * **Modo Solo BLE:** Permite controlar el dispensador en entornos sin router o acceso a internet mediante *Nordic UART Service (NUS)*.

---

## 🛠️ Arquitectura y Stack Tecnológico

| Componente | Tecnología | Descripción |
| :--- | :--- | :--- |
| **App Móvil** | Python 3.12 + Flet | Interfaz oscura adaptativa (`SafeArea`) con animaciones de nivel y notificaciones externas (`plyer`). |
| **Transporte** | `requests` + `bleak` | Cliente HTTP REST (`GET /estado`, `POST /comando`) y cliente GATT BLE. |
| **Firmware** | MicroPython (ESP32) | Lectura filtrada por mediana de 5 muestras, servidor HTTP puerto 80 y periférico BLE (`ubluetooth`). |
| **CI/CD** | GitHub Actions | Compilación automatizada de `app-release.apk` con permisos de red, notificaciones y Bluetooth. |

---

## 🔌 Diagrama de Conexiones (ESP32)

| Componente | Pines en el Componente | Pines GPIO ESP32 |
| :--- | :--- | :--- |
| **Sensor Ultrasónico Almacén (HC-SR04)** | `TRIG` / `ECHO` | `D27` / `D26` |
| **Sensor Ultrasónico Plato (HC-SR04)** | `TRIG` / `ECHO` | `D25` / `D33` |
| **Servomotor Compuerta (MG996R)** | Señal PWM (`50 Hz`) | `D32` |

---

## 📂 Estructura del Repositorio

```text
petfeeder_app/
├── main.py                         # Aplicación móvil en Python/Flet (Wi-Fi + BLE)
├── requirements.txt                # Dependencias (flet, requests, plyer, bleak)
├── esp32/
│   └── main.py                     # Firmware MicroPython para el ESP32
└── .github/
    └── workflows/
        └── build_apk.yml           # Pipeline de compilación automática del APK
