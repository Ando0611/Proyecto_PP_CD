# Calculadora Distribuida — Cómputo Distribuido, Proyecto Tercer Parcial

Evolución del sistema ADS del segundo parcial. Se conservan el Campo de
Datos (nodos en malla completa), las células GUI y servidor, el broadcast y
los Códigos de Contenido, y se agregan:

- **Protocolo de foliado** (folio, huella, ACK, Min. # de ACK y eventos).
- **Carga dinámica de microservicios** (genes activos cargados de disco).
- **Protocolo de autorrecuperación** (clonación controlada, sin "cáncer").
- **Gestor de Servicios** (alta, baja y modificación de genes con topología).

Todo funciona sin unidad central ni nodo maestro, y sin depender de que el
Gestor permanezca activo. Se usan sockets TCP y solo la librería estándar
de Python.

## 1. Programas

- **Nodo del Campo de Datos** (`node/node.py`): forma la malla, acepta
  conexiones de células y retransmite todo por broadcast. Agrega su id a la
  huella de cada mensaje y publica su latido (`HB_NODO`) con sus conexiones
  activas. No calcula ni decide quién atiende.
- **Célula servidor** (`server/server.py`): programa base genérico, **sin**
  lógica de suma, resta, multiplicación ni división. Su funcionalidad está
  en sus genes activos. Puede arrancar sin genes.
- **Célula cliente GUI** (`client/client.py`): captura la operación, maneja
  el ciclo de vida del evento con su folio y muestra solo sus respuestas.
- **Gestor de Servicios** (`gestor/gestor.py`): GUI administrativa que
  muestra la topología y da de alta, baja o modifica genes en las células.
- **Microservicios** (`microservicios/`): `SUM_v1.py`, `SUM_v2.py`,
  `SUB_v1.py`, `MUL_v1.py`, `DIV_v1.py`.
- **Módulos comunes** (`common/`): `protocol.py` (mensajes y constantes),
  `genes.py` (carga dinámica) y `topologia.py` (tabla distribuida de
  células).

El mismo programa sirve para cualquier número de instancias; nada depende
de que sean cuatro nodos.

## 2. Protocolo de conexión (heredado)

Mensajes JSON de una línea sobre TCP.

- Quien se conecta a un nodo envía primero:
  `{"tipo": "conexion", "entidad": "nodo" | "gui" | "servidor" | "gestor", "id": "..."}`
- El nodo contesta `{"tipo": "conexion_ok", "entidad": "nodo", "id": "N1"}`.
- La malla se forma con `--vecinos`: cada nodo nuevo se conecta a los que ya
  están iniciados.

## 3. Broadcast y prevención de ciclos (heredado)

- El nodo reenvía cada mensaje a todas sus conexiones excepto a aquella por
  la que llegó.
- Cada nodo recuerda los ids recientes de mensajes ya procesados; si uno
  llega otra vez se descarta y no se retransmite.
- El nodo ya **no** filtra respuestas duplicadas: eso ahora lo resuelve el
  foliado (solo calcula la célula ejecutora asignada).

## 4. Formato de mensajes y Códigos de Contenido

Todo mensaje de broadcast lleva `id`, `codigo`, `origen` y `huella`.

| Código                          | Significado                                                        |
|---------------------------------|--------------------------------------------------------------------|
| `<S>_REQ` (`SUM`, `SUB`, `MUL`, `DIV`) | Solicitud de operación. Inicio del evento                    |
| `ACK`                           | Una célula con el gen `S` activo confirma que puede atender        |
| `EVT_CONF`                      | La GUI confirma el evento y nombra a la célula ejecutora           |
| `<S>_RES`                       | Respuesta de la ejecutora                                          |
| `EVT_FIN`                       | La GUI da por terminado el evento                                  |
| `HB`                            | Latido de una célula servidor (genes activos)                      |
| `HB_NODO`                       | Latido de un nodo (conexiones activas)                             |
| `CLON`                          | Una célula anuncia que va a clonar a una célula perdida            |
| `SVC_ALTA` / `SVC_BAJA` / `SVC_MOD` | Órdenes del Gestor de Servicios                                |
| `SVC_RES`                       | Respuesta de una célula a una orden del Gestor                     |

Ejemplo de solicitud:

```json
{"id": "uuid", "codigo": "SUM_REQ", "origen": "GUI-1a2b", "huella": ["GUI-1a2b", "N1"],
 "folio": "GUI-1a2b-1", "a": 5.0, "b": 3.0}
```

## 5. Protocolo de foliado

- **Evento:** cada solicitud de una GUI. Se identifica con el folio
  `<id GUI>-<consecutivo>`.
- **Huella:** lista con la trayectoria lógica del mensaje (quién lo generó y
  los nodos y células por los que pasó).
- **ACK:** respuesta de cada célula que tiene activo el gen del Código de
  Contenido solicitado.
- **Min. # de ACK:** mínimo de ACK para aceptar el evento (por omisión 2,
  configurable con `--min-ack` en la GUI).

Ciclo de vida del evento (columna "estado" de la GUI):

1. **Inicio** — la GUI envía `<S>_REQ` con folio y huella → `INICIADO`.
2. **Confirmación** — al cerrar la ventana de ACK, si llegaron al menos
   Min. # de ACK, la GUI envía `EVT_CONF` con una ejecutora → `CONFIRMADO`.
   Si no, → `RECHAZADO`. La GUI indica qué células esperadas no dieron ACK.
3. **Procesamiento** — la ejecutora calcula y envía `<S>_RES` → `PROCESANDO`.
4. **Finalización** — llega la respuesta con el folio y la GUI envía
   `EVT_FIN` → `FINALIZADO`.

**Tolerancia a fallas:** basta con alcanzar el Min. # de ACK aunque no
respondan todas las células esperadas; si la ejecutora no responde a tiempo,
el evento se reasigna a la siguiente célula que dio ACK. Si ninguna responde,
→ `FALLIDO`.

Cada GUI solo atiende ACK y respuestas dirigidas a ella cuyo folio está en
su tabla de eventos; lo demás lo ignora. Las células servidor solo calculan
si `EVT_CONF` las nombra ejecutoras.

## 6. Carga dinámica de microservicios

Cada microservicio es un archivo `.py` en `microservicios/` que declara
`SERVICIO`, `VERSION` y `ejecutar(a, b)`. El mecanismo (`common/genes.py`):

- **Localizar:** el archivo debe existir dentro de `microservicios/`.
- **Validar:** el módulo debe declarar `SERVICIO`, `VERSION` y `ejecutar()`.
- **Cargar:** se lee del disco y se ejecuta en memoria (`importlib`).
- **Activar:** la célula lo guarda en su tabla de genes activos.
- **Descargar:** la célula lo quita de su tabla; como el módulo no se
  registra en `sys.modules`, deja de existir en memoria.

## 7. Gestor de Servicios y topología

- La topología se arma con los latidos que viajan por broadcast: `HB_NODO`
  da los nodos disponibles y las células conectadas a cada uno; `HB` da los
  genes activos de cada célula servidor.
- **Alta** (`SVC_ALTA`): la célula carga el microservicio de disco y lo activa.
- **Baja** (`SVC_BAJA`): la célula lo desactiva y lo descarga.
- **Modificar** (`SVC_MOD`): la célula sustituye el gen de ese servicio por
  otro archivo (por ejemplo `SUM_v1.py` → `SUM_v2.py`).
- Si el Gestor se cierra, las células conservan sus genes y siguen atendiendo.

## 8. Protocolo de autorrecuperación

Cada célula servidor, cada GUI y el Gestor tienen **su propia copia** de la
tabla de células (`common/topologia.py`); no hay registro central.

- **Detección:** una célula que deja de latir más de `TIMEOUT_FALLA`
  segundos teniendo genes activos se marca como *perdida*.
- **Cuándo clonar:** para cada servicio `S`, si
  `vivas(S) < requeridas(S)` (requeridas = vivas + perdidas) hay capacidad
  perdida.
- **Quién clona:** una sola célula, elegida de forma determinista entre las
  vivas (todas llegan a la misma elección), anuncia `CLON` y lanza una nueva
  célula con los mismos genes de la perdida. Las demás no clonan.
- **Cuándo detener:** cuando el latido del clon aparece (trae
  `"reemplaza": <id de la perdida>`), la perdida deja de contar y la
  clonación se detiene.
- **Prevención del "cáncer":**
  - Una célula ya reemplazada que vuelve a latir (por ejemplo, una que
    estaba suspendida) se retira sola.
  - Si aparecieran dos clones de la misma célula perdida, se retira uno.
  - Si el clon no aparece en `ESPERA_CLON` segundos se reintenta, con un
    máximo de `MAX_INTENTOS_CLON` intentos por célula perdida.
  - Una baja hecha desde el Gestor quita el gen antes de que la célula
    falle, por lo que no genera capacidad perdida ni clonación.

Los valores de tiempos y límites están en `common/protocol.py`.

## 9. Requisitos

- Python 3.9 o superior con Tkinter. Solo se usa la librería estándar.
- En macOS, si la ventana sale en negro, instalar Tk con
  `brew install python-tk`.

## 10. Cómo ejecutar la demostración

Todo se corre desde la carpeta del proyecto, en este orden: nodos, células
servidor, GUI y Gestor.

### 10.1 Los 4 nodos (una terminal por nodo, en este orden)

```bash
python3 node/node.py --id N1 --port 6001
```

```bash
python3 node/node.py --id N2 --port 6002 --vecinos 127.0.0.1:6001
```

```bash
python3 node/node.py --id N3 --port 6003 --vecinos 127.0.0.1:6001 127.0.0.1:6002
```

```bash
python3 node/node.py --id N4 --port 6004 --vecinos 127.0.0.1:6001 127.0.0.1:6002 127.0.0.1:6003
```

### 10.2 Las 16 células servidor (una sola terminal)

Una de cada operación por nodo. Con `--genes` cada célula arranca con ese
microservicio ya cargado:

```bash
for puerto in 6001 6002 6003 6004; do
  for gen in SUM_v1.py SUB_v1.py MUL_v1.py DIV_v1.py; do
    python3 server/server.py --nodo 127.0.0.1:$puerto --genes $gen &
  done
done
```

Una célula también puede arrancar **sin genes** y recibirlos después desde
el Gestor:

```bash
python3 server/server.py --nodo 127.0.0.1:6001
```

### 10.3 Las 4 células GUI (una terminal por GUI)

```bash
python3 client/client.py --nodo 127.0.0.1:6001
python3 client/client.py --nodo 127.0.0.1:6002
python3 client/client.py --nodo 127.0.0.1:6003
python3 client/client.py --nodo 127.0.0.1:6004
```

Opcional: `--min-ack N` para cambiar el Min. # de ACK de esa GUI.

### 10.4 El Gestor de Servicios

```bash
python3 gestor/gestor.py --nodo 127.0.0.1:6001
```

### 10.5 Para apagar todo

- Nodos, GUI y Gestor: `Ctrl+C` en su terminal o cerrar la ventana.
- Células servidor: `pkill -f server/server.py`.
- Si un nodo dice que el puerto ya está en uso: `pkill -f node/node.py` y
  volver a empezar.

Para simular la falla de una célula (escenario de autorrecuperación) se
puede matar su proceso con `kill <pid>`; el pid aparece en la consola de la
célula.

### 10.6 Demostración automática (para el video)

`demo/demo.py` abre todo lo anterior (4 nodos, 16 células servidor, 1 célula
sin genes, 4 GUI y el Gestor) y ejecuta los 8 escenarios uno por uno. Escribe
en las ventanas reales de las GUI y del Gestor (llena los operandos y oprime
los botones), y en la terminal narra cada escenario y muestra el folio, los
ACK, la huella y los clones observados en la red.

```bash
python3 demo/demo.py                # Enter para pasar al siguiente paso
python3 demo/demo.py --auto 8       # avanza solo, 8 s en cada pausa
python3 demo/demo.py --consolas     # (macOS) abre una Terminal por nodo y otra para las células
```

Las bitácoras de nodos y células quedan en `demo/logs/`. Al terminar, el
guion cierra todos los procesos.

## 11. Prueba automática

`tests/test_tercer_parcial.py` levanta 4 nodos y 4 células sin genes, simula
una GUI y el Gestor con sockets y verifica: alta desde el Gestor, foliado
(folio, huella, ACK, Min. # de ACK), que otra GUI ignora respuestas ajenas,
rechazo por falta de ACK, modificación (SUM v1 → v2), baja, falla de una
célula, clonación y que la clonación se detiene.

```bash
python3 tests/test_tercer_parcial.py
```

## 12. Estructura del proyecto

```
├── common/
│   ├── protocol.py      # Mensajes JSON, Códigos de Contenido, constantes
│   ├── genes.py         # Carga dinámica de microservicios
│   └── topologia.py     # Tabla distribuida de células (latidos, fallas)
├── node/node.py         # Nodo del Campo de Datos (malla, broadcast, huella)
├── server/server.py     # Célula servidor genérica (genes, ACK, autorrecuperación)
├── client/client.py     # Célula cliente GUI (foliado)
├── gestor/gestor.py     # Gestor de Servicios (topología, alta/baja/modificación)
├── microservicios/      # Genes: SUM_v1, SUM_v2, SUB_v1, MUL_v1, DIV_v1
├── demo/demo.py         # Demostración automática de los 8 escenarios
├── tests/test_tercer_parcial.py
└── README.md
```
