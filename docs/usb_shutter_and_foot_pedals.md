<p align="left">
  <img src="../openscribe/static/assets/sok-logo.png" alt="Servants of Knowledge" width="72" />
</p>

# USB Shutter Buttons & Foot Pedals — SOK OpenScribe Purchasing Guide (India)

**Prepared for:** Servants of Knowledge (`servantsofknowledge.in`) · SOK OpenScribe Stations  
**Trigger Support Built Into OpenScribe:** **`Space`** or **`F13`** (`Capture` tab — recommended: **`F13`**)  
**Date:** December 2026

---

## Visual Overview

| USB Foot Pedals (Hands-Free Capture) | Desktop & Cradle-Mounted USB Shutter Buttons |
| :---: | :---: |
| ![Single and Triple USB Foot Pedals](assets/usb_foot_pedals.jpg) | ![Programmable Macro Keypad and Cradle USB Dome Button](assets/usb_shutter_buttons.jpg) |
| *Left: Single USB HID Foot Switch · Right: 3-Pedal Studio Footswitch* | *Left: 3-Key Programmable Macro Pad · Right: 100mm/Arcade USB Button* |

---

## 1. Ready-to-Buy USB Foot Pedals (India)

| Option | Mapping & Linux Plug-and-Play | India Price (INR) | India Purchase Links |
|---|---|---:|---|
| **Elgato Stream Deck Pedal** *(3-Pedal Steel Unit)* | 3 rugged switches, interchangeable spring tension; local India stock | **₹9,100 – ₹9,800** | • [Vishal Peripherals (10GBF9901)](https://vishalperipherals.com/products/elgato-stream-deck-pedal-hands-free-studio-controller-10gbf9901)<br>• [Computech Store](https://computechstore.in/product/elgato-stream-deck-pedal/) |
| **PCSensor / iKKEGOL Single USB Pedal** *(FS220 / FS1_P)* | Stores **`F13`** or **`Space`** in onboard flash (program once on Win/Mac or Linux `footswitch` CLI; zero driver needed thereafter) | **₹1,800 – ₹3,500** *(imported)*<br>₹1,200–₹2,500 *(generic HID)* | • [Amazon.in — USB Foot Switch](https://www.amazon.in/s?k=usb+foot+switch)<br>• [Amazon.in — USB Foot Pedal](https://www.amazon.in/s?k=usb+foot+pedal)<br>• [PCSensor Official Info](https://www.pcsensor.com/) |
| **PCSensor / iKKEGOL Triple USB Pedal** *(FS23)* | Map Left = **`F13`** (Shoot), Center = **`R`** (Retake), Right = **`→`** (Next spread) | **₹3,000 – ₹5,500+** *(imported)* | • [Amazon.in — USB Foot Switch](https://www.amazon.in/s?k=usb+foot+switch) *(or Desertcart / Ubuy India cross-border)* |
| **X-keys XK-3 / Smart Foot Pedal** | Heavy commercial broadcast switch with onboard HID flash | **₹22,000 – ₹27,000+** *(imported)* | • Cross-border order via Desertcart / Ubuy India |

> **Important Buying Note:** Avoid un-programmable **audio transcription pedals** (e.g., standard VEC Infinity) unless you want extra OS remapping tools—look for **programmable USB HID keyboard pedals**.

---

## 2. Desktop & Cradle-Mounted USB Shutter Buttons (India)

| Option | Behavior / Best Use | India Price (INR) | India Purchase Links |
|---|---|---:|---|
| **2-Key / 3-Key Programmable Macro Keypad** *(SayoDevice O2C / O3C, QMK/VIA)* | Crisp mechanical keys; map Key 1 = **`F13`** (Shoot), Key 2 = **`R`** (Retake), Key 3 = **`→`** (Next spread) | **₹2,500 – ₹4,800** *(imported)* | • [Amazon.in — USB Macro Keypad](https://www.amazon.in/s?k=usb+macro+keypad) *(also Desertcart India / Ubuy India)* |
| **Delcom Industrial USB HID Big Button** | Pre-enclosed heavy desktop slap button, onboard HID mapping | **₹5,500 – ₹11,500** *(imported)* | • Global import via Desertcart India / Ubuy India / Delcom |
| **DIY Cradle-Rail USB Button (`F13` Native HID)** *(Recommended for multi-station fleet)* | Mounts directly on cradle front rail; zero drivers on Ubuntu/macOS/Windows; debounced `KEY_F13` firmware | **~₹550 – ₹1,200** per station | • [Seeed Studio XIAO RP2040 — Robu.in](https://robu.in/product/seeed-studio-xiao-rp2040-v1-0/)<br>• [Pro Micro Type-C (ATmega32U4) — Robu.in](https://robu.in/product/pro-micro-type-c-microcontroller-development-board-for-arduino/)<br>• [Unwelded Pro Micro Type-C — Robu.in](https://robu.in/product/unwelded-type-c-usb-pro-micro-atmega32u4-5v-16mhz-board-module/)<br>• [30mm LED Arcade Button — Robu.in](https://robu.in/product/30mm-led-arcade-crystal-button-yellow-green-red-blue/)<br>• [24mm LED Arcade Button — Robu.in](https://robu.in/product/24mm-led-arcade-button-red-for-gaming-projects/) |

---

## 3. Why Program **`F13`** Instead of **`Space`** — & DIY `F13` Sketch

- **Zero typing accidents:** OpenScribe triggers capture on both `Space` and **`F13`**. Programming your foot pedal / cradle button to **`F13`** guarantees tapping it while editing book titles/notes never inserts accidental spaces.
- **2-Pin Cradle Wiring (Pro Micro / XIAO):** Wire one switch terminal to **`GND`** and the other to **`Pin 2`** (`INPUT_PULLUP`). Use this tiny Arduino HID sketch (works identically in Docker/Ubuntu/macOS):

```cpp
#include <Keyboard.h>
const int BTN = 2;
bool prev = HIGH;
void setup() { pinMode(BTN, INPUT_PULLUP); Keyboard.begin(); }
void loop() {
  bool cur = digitalRead(BTN);
  if (prev == HIGH && cur == LOW) { Keyboard.press(KEY_F13); delay(40); Keyboard.release(KEY_F13); delay(250); }
  prev = cur;
}
```

---
*Servants of Knowledge · [servantsofknowledge.in](https://servantsofknowledge.in) · SOK OpenScribe*
