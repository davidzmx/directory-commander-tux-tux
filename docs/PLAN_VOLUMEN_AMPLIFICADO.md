# Plan: volumen por encima del 100% en el reproductor

**Estado:** implementado. Lo que cambió respecto al plan al probarlo:

- **Ninguna salida se desconecta del reproductor.** Con el motor FFmpeg, quitar la salida normal (o la de búferes) y volver a ponerla hace que el programa caiga al destruir el reproductor. La normal se queda conectada con volumen 0, y la de búferes se conecta la primera vez y se queda.
- **El audio va en un hilo propio.** Los búferes llegan cuando su fotograma ya se está mostrando, así que lo que se guarda en la tarjeta es retraso. Con 20 ms, un parón de 30 ms de la interfaz ya cortaba.
- **Cola de 40 ms:** el sonido va 50-60 ms por detrás de la imagen, y no hay cortes con parones de la interfaz de hasta 50 ms. Los de 80 ms cortan unos 50 ms de cada 2 s.
- **Los saltos los marca la interfaz.** Cuando la posición salta 1 s o más, se descarta lo que llegue lejos de ella. El aviso de «trozo que no sigue al anterior» se mantiene para vaciar la cola.
- **El arreglo de las DLL va en el arranque del programa, no al importar el paquete.** Con el motor FFmpeg en las pruebas aparecieron un cuelgue intermitente al soltar el archivo (`setSource(QUrl())`) y una caída intermitente al destruir ventanas. Investigado después: el cuelgue era `QMediaPlayer.stop`, que no suelta el GIL mientras el hilo del motor lo pide (se para con `invokeMethod`), y la caída era el trabajador del refuerzo, destruido con `deleteLater` en su hilo siendo de Python (ahora se reutiliza). Las pruebas siguen con el motor de Windows salvo con `DCTT_TEST_FFMPEG=1`.
- **El ataque del limitador es inmediato,** en vez de 2 ms. Con 2 ms, el primer instante de un golpe fuerte pasaba de 1.

## Qué se quiere

Subir el volumen por encima del 100% en vídeos y audios con el sonido o las voces bajos, sin que suene distorsionado.

## Lo que ya se sabe (prueba de concepto)

La prueba está en un programa aparte, fuera del proyecto. Usa dos vídeos sintéticos con pitidos en instantes conocidos.

**Cómo funciona.** Qt entrega el audio ya decodificado con `QAudioBufferOutput`. Se le aplica la ganancia y se envía a la tarjeta con `QAudioSink`. `QAudioOutput`, el de ahora, no pasa de 1: Qt lo recorta.

**Resultados:**

| Situación | Resultado |
|---|---|
| Reproducción normal | Desfase con la imagen de unos 5 ms. Los búferes (20 ms) llegan al ritmo exacto, 1,00×. |
| Pausar y seguir | No llegan búferes en pausa; al seguir, todo bien. |
| Saltar | Unos 42 ms de desfase, y llega un búfer del sitio anterior. Hay que descartarlo y vaciar la cola. |
| Velocidad ×2 | El audio llega al doble de ritmo sin comprimir y se acumulan segundos de retraso. No sirve tal cual. |
| Coste en Python puro (sin numpy) | Alrededor del 1% de un núcleo. |

**Distorsión:**
- Un limitador que actúa muestra a muestra distorsiona del 25 al 42% con audio fuerte ×3. Es casi igual que recortar.
- Un **limitador por envolvente** baja la ganancia en 2 ms si la salida va a pasar del techo, y la recupera en 250 ms. Así se queda en 0,13% como mucho. Lo bajo se sube tal cual.

**Requisito: solo funciona con el motor FFmpeg de Qt.** El motor de Windows no entrega búferes.
- **Empaquetado**, el motor FFmpeg carga bien. Se comprobó congelando un programa mínimo de prueba con PyInstaller.
- **Desde el código, con el Python de la Microsoft Store**, no carga. Python 3.8+ no busca las DLL en el PATH, y las de FFmpeg (`avcodec-63.dll` y demás) están en la carpeta de PySide6, no junto al complemento. Qt pasa entonces al motor de Windows sin avisar. Por eso, desde el código las pruebas y el reproductor usan hoy el motor de Windows.

## Diseño

### Cuándo se usa cada camino

| Volumen | Velocidad | Camino |
|---|---|---|
| 0–100% | cualquiera | Como ahora: `QAudioOutput.setVolume((v/100)²)` |
| más de 100% | ×1 | Amplificado: `QAudioBufferOutput` → ganancia + limitador → `QAudioSink` |
| más de 100% | distinta de ×1 | Como ahora, con tope 100%. El tooltip lo dice. |

Si el motor no entrega búferes (el de Windows, u otro sin soporte), se vuelve al camino normal con tope 100%. Esto se detecta así: está reproduciendo y no ha llegado ningún búfer en 500 ms. El tooltip explica por qué no pasa de 100.

### La curva

Por encima de 100 se sigue la misma curva que por debajo: `ganancia = (v/100)²`. Así, 150% es ×2,25 (+7 dB) y 200% es ×4 (+12 dB). El limitador evita que lo fuerte se sature.

### Piezas

- **`core/audio_gain.py`** (nuevo, sin Qt; se prueba sin interfaz):
  - `EnvelopeLimiter(rate, channels, ceiling=0.95, attack_ms=2, release_ms=250)`.
  - `process(samples, gain) -> samples`. Recibe muestras intercaladas de tipo float o int16 (los formatos que da Qt).
  - Guarda su estado entre búferes, para que no haya saltos en las uniones, y tiene `reset()` para usarlo tras un salto.
- **`ui/audio_boost.py`** (nuevo): `AudioBoost(QObject)`.
  - Es dueño de `QAudioBufferOutput`, `QAudioSink`, la cola pendiente y un temporizador que la vacía.
  - `attach(player)` y `detach(player)`: cambian entre `setAudioOutput(None)` + `setAudioBufferOutput(...)` y lo de antes.
  - **Saltos:** cuando el `startTime` de un búfer no sigue al anterior (diferencia de más de 50 ms), vacía la cola y la tarjeta y reinicia el limitador. Así cubre cualquier `setPosition`, que hay más de diez en el reproductor (segmentos, bucles, saltos), sin tocar cada una.
  - **Búferes atrasados:** descarta los que están a más de 200 ms de `player.position()`.
  - **Pausa y parada:** `sink.suspend()` y `resume()`; al parar o cambiar de archivo, `reset()`.
  - **Silenciar:** no escribe en la tarjeta (o pone su volumen a 0).
  - **Cambio de dispositivo de salida:** escucha `QMediaDevices.audioOutputsChanged` y recrea la salida en el dispositivo predeterminado.
- **`ui/media_player.py`**:
  - El control de volumen va de 0 a 200. `_apply_volume` decide el camino y conecta o suelta `AudioBoost`.
  - `set_playback_rate` vuelve al camino normal si la velocidad no es ×1, y al amplificado si vuelve a ×1.
  - `VolumeSlider` pinta una marca en 100. Lo que pasa de 100 va en otro color, el de aviso del tema.
  - Tooltip: «Volumen: 150%».
  - En la configuración, `viewer_volume` admite hasta 200. Los valores guardados de antes valen igual.

### Arreglo previo: motor FFmpeg al ejecutar desde el código

En el arranque, en Windows y sin empaquetar: `os.add_dll_directory(carpeta de PySide6)`, guardando el objeto que devuelve para que no se retire.
- Con esto, desde el código se usa el mismo motor que el programa empaquetado.
- **Ojo:** las pruebas de vídeo y audio pasarán a usar el motor FFmpeg. Si alguna dependía del motor de Windows, saldrá en esta fase y no mezclada con lo nuevo.

## Fases

0. **Motor FFmpeg desde el código.** El arreglo de arriba, más una prueba que mire que el motor cargado es FFmpeg (Windows, sin empaquetar). Suite completa.
1. **`core/audio_gain.py`**, con pruebas puras:
   - nunca pasa de 1;
   - deja intacto lo que no llega al techo;
   - distorsión menor del 0,5% con un seno saturado ×3;
   - sin saltos entre búferes;
   - mono, estéreo, float e int16;
   - `reset()`.
2. **`ui/audio_boost.py`**, probado con búferes fabricados y una salida falsa:
   - un salto vacía la cola;
   - un búfer atrasado se descarta;
   - pausa y parada;
   - silenciar;
   - si no llegan búferes, vuelve al camino normal.
3. **Integración en `MediaPlayer`**: control 0–200 con su dibujo y tooltip, el cambio de camino, la velocidad, la configuración y `settings_io`.
   - Pruebas: con 150% el reproductor usa `QAudioBufferOutput`; con 100% o ×2 usa `QAudioOutput`; el valor 200 se guarda y se carga.
4. **Comprobación real.** Con el programa empaquetado y vídeos de prueba, en Windows y en Linux:
   - medir la sincronía con el mismo método de la prueba de concepto;
   - escuchar cómo suena un vídeo real con voces bajas;
   - mirar que no haya cortes mientras la interfaz está ocupada, por ejemplo cargando una carpeta grande.
5. **Traducciones (`en.json`) y `ESTADO.md`.** Suite completa y `dist`.

## Riesgos

- **Cortes si la interfaz se bloquea.** Los búferes se procesan en el hilo de la interfaz, y la tarjeta solo guarda unos 100 ms. Si la interfaz se para más tiempo, habrá un corte de sonido. Primero se mide (fase 4). Si pasa, el proceso y `QAudioSink` se llevan a un hilo propio.
- **Retraso de la tarjeta.** La prueba no mide el retraso de la propia tarjeta de sonido, que suele ser de 10 a 30 ms. El camino normal de Qt puede que lo compense y este no. Se mira en la fase 4. Si se nota, se adelanta el audio esa cantidad, con `QAudioSink.bufferSize()` y lo procesado.
- **El salto al pasar de 100.** Al cruzar 100 con el vídeo en marcha, se cambia de salida, y eso puede dar un pequeño corte. Es aceptable si solo pasa al cruzar el 100. Se comprueba en la fase 4.
- **Linux y macOS.** El motor FFmpeg es el predeterminado allí. `QAudioSink` funciona con PulseAudio/PipeWire y CoreAudio, pero hay que probarlo en cada sistema.

## Fuera de este plan

- **«Realzar voces»:** un compresor que sube lo bajo sin subir lo fuerte, o un ecualizador para la banda de la voz. Sería un interruptor aparte que reutiliza `core/audio_gain.py`.
- **Velocidad distinta de ×1 con amplificación:** habría que estirar el audio para que no cambie de tono.
- **El panel de efectos del editor de audio:** tiene su propio reproductor y no se toca.

## Decidido

- **Tope del control: 200%** (+12 dB).

## Después: opción en Preferencias

- Desactivado de serie (`viewer_volume_boost`). Desactivado, el control llega a 100, como antes.
- El máximo se elige (`viewer_volume_max`, de 110 a 400%, 200 de serie). A 400 la ganancia es ×16: lo bajo se oye mucho más y el limitador comprime más los momentos fuertes.
- Un clic en la marca de 100 vuelve al 100%.
- Botón junto al de silencio para activarlo o desactivarlo al momento, con el máximo de Preferencias; cambia todos los reproductores abiertos.
- El control lleva escrito el porcentaje, y lo que pasa de 100 va en degradado (verde, amarillo, rojo) con una marca cada 100.
