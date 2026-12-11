# Registro de decisiones · estigia-bench v1.0

Registro vivo del rediseño del benchmark (Objetivo 4, Pluton UPV · Departamento de IA & Payload).
Recoge qué se decide y por qué, y también las ideas descartadas, para que quien venga después no repita el camino.

> Copia del documento de trabajo "Registro de decisiones · estigia-bench v1.0" (Claude Docs). Este fichero es la versión que se versiona en el repositorio.

## Decisiones

**D1 · 1 dic 2026 · Prompts a medida antes de congelar (opción B).**
El set v1.0 se congela hasta junio, así que se diseña ya desde el uso previsto de la misión: perfil de uso, banco de 30–40 preguntas por categorías con pesos, parámetros fijados y congelado.
Motivo: congelar las 10 preguntas provisionales de `evaluator.py` arrastraría una carga genérica todo el curso.

**D2 · 1 dic 2026 · Un perfil de carga por uso.**
Estigia tiene dos usos: investigación y divulgación (demos, también con niños). Cada perfil es un escenario propio y se reporta por separado, sin promediarlos.
Pendiente: qué pregunta realmente el uso de investigación al LLM (la telemetría la responde el SVM).

**D3 · 1 dic 2026 · Dos latencias; cada perfil destaca la suya.**
Se miden el tiempo hasta el primer token (TTFT) y el tiempo total. En divulgación pesa el primer token; para Energía y el resto, el total.
Se documenta siempre desde dónde se cuenta (llamada HTTP al modelo frente a entrada del usuario).

**D4 · 1 dic 2026 · Suite de sesión simulada sin enfriamiento.**
Preguntas del banco con llegadas aleatorias (semilla fija) y conversaciones de varios turnos. No se enfría entre preguntas: el calor acumulado y el throttling son justo lo que se quiere medir.

**D5 · 1 dic 2026 · Suite extra de concurrencia.**
El uso principal es individual, pero se mide cómo se degrada el rendimiento con 1, 2 y 4 usuarios simultáneos, con Ollama en cola frente a modo paralelo, en lazo abierto.
Hipótesis: al estar limitados por memoria, atender en lote puede subir los tokens/s totales.

**D6 · 1 dic 2026 · Registro de uso real hasta junio.**
Cada interacción real se guarda en JSONL (tokens de entrada y salida, turno, historial, tiempos, hueco desde la anterior, fuente) para validar los pesos de la v1.0 y diseñar la v2.0 con datos.

**D7 · 1 dic 2026 · Estadística y modelos donde aporten.**
Además de mediana e IQR: percentil 95 e intervalos de confianza. Modelos (regresión por cuantiles, modelos mixtos, PCA para control de calidad de runs) solo donde mejoren o aclaren el resultado.

**D8 · 1 dic 2026 · Estructura del nuevo benchmark por familias.**
- Sistema (S0) y componentes (S3, S4): se mantienen en concepto, pero cada suite se revisa a fondo y se rediseña lo que falle (p. ej. S3 con el tokenizador de Estigia3).
- Barridos: S5 y S9, revisados; cuantización si hay variantes del modelo.
- Escenarios: nuevos del todo (uno por perfil, varios turnos, sesión simulada).
- Estrés: soak rediseñado + ciclos de trabajo + identificación térmica.
- Concurrencia: nueva, como extra.
- Energía: S1 y S2 calibradas, energía neta y bruta, políticas de `keep_alive`.

Motivo de no rehacer todo desde cero: no mejora la medida y rompe la comparación con la fase 0.

**D9 · 1 dic 2026 · El escenario central es el pase (según el ConOps, PLUTON-COP-001).**
- La CM5 está apagada fuera de los pases y se enciende 30–60 s antes del AOS (t1): en cada pase hay carga en frío y la primera pregunta llega con la caché KV fría.
- Pase de hasta ~7 min; LoRa abre hacia AOS + 0:45 y deja de admitir mensajes en LOS − 30 s (t2): quedan ~5–6 min de chat.
- Usuarios: público general con una app tipo chat en el móvil, por Bluetooth a estaciones LoRa portátiles; varias personas pueden escribir en el mismo pase.
- La placa arranca fría y trabaja ~6 min, así que el soak de 10 min no representa el uso real.

Pendiente: límite de tamaño de mensaje LoRa (no está en el Drive; el ConOps indica que falta el link budget de los mensajes).

**D10 · 1 dic 2026 · Categorías del banco a partir de datos.**
Fuente: `EstigiaDataset_3` de Francisco (~1.100 preguntas con respuesta, en es/en/ca; categorías asignadas en ~65 % de las filas, ver D11; es de entrenamiento, no de uso real).
Plan: embeddings multilingües + clustering (k-means o HDBSCAN, número de grupos por silueta), nombrar cada grupo, quitar telemetría (la responde el SVM) y contar tokens por pregunta e idioma.

**D11 · 1 dic 2026 · Resultados del análisis del dataset (pasos 1–4).**
- Limpieza: de 1.111 filas quedan 1.008 preguntas únicas (sin telemetría, duplicados ni errores `#VALUE!`). Se usa el bloque trilingüe `question_es/en/ca`; la columna `question` (90 % inglés) no está alineada con él.
- Clustering (embeddings `paraphrase-multilingual-mpnet-base-v2` + k-means; silueta baja para todos los k, 0,17–0,21; máximo en k = 6, pero k = 6 mete el 39 % de las preguntas en un solo grupo, así que se elige k = 10, con silueta casi igual). Temas: charla y preguntas personales a Estigia (150), satélites en general (129), UPV (112), LoRa (104), CubeSats (101), órbitas (98), PLN/IA (97), ESA (88), misiones espaciales (68), cohetes (61). ARI con las categorías de Francisco: 0,44.
- Coherencia de las categorías (regresión logística multinomial sobre 30 componentes principales, CV 5 pliegues, en R): accuracy 0,83. F1: cubesat 0,97, lora 0,79, upv 0,77, estigia 0,75, esa 0,63 (el 40 % de esa se confunde con estigia). Casi todos los errores van hacia o desde estigia. "estigia" no es un tema: aparece repartida por todos los clusters y actúa como cajón de sastre. Por eso el clasificador mandaría casi todo lo "sin categoría" a "estigia". Para el banco se usan los 10 temas de los datos, no esas etiquetas.
- Tokens por pregunta (tokenizador real): Llama 3.2 (Estigiav0) mediana es 14 / en 9 / ca 15; Salamandra (Estigia3) es 12 / en 9 / ca 11; p95 ≤ 24. El system prompt actual pesa 154 (Llama) y 123 (Salamandra) tokens. La entrada la domina el system prompt, no la pregunta: el banco influye en el rendimiento sobre todo por la longitud de la respuesta y por el historial, no por la longitud de la pregunta.
- Desalineamiento (corregido tras revisar una muestra de 50 pares, 46 mal): las columnas question_es/en/ca están desplazadas exactamente 2 filas en todo el fichero (la traducida de la fila i es la pregunta de la fila i+2). La categoría pertenece a la pregunta traducida, así que el análisis del banco es válido. Corrigiendo el desplazamiento, el par traducido encaja igual que el original (83 % frente a 82 % con similitud > 0,5). Fichero corregido: `datos/EstigiaDataset_3_corregido.csv`. No consta en el Drive qué columnas se usaron en el fine-tuning; por decisión de Antonio, se deja documentado para quien entrene el modelo y el benchmark sigue adelante.

**D12 · 1 dic 2026 · Todo se guarda y cada análisis va a un informe R Markdown → PDF.**
Estilo de los trabajos de MDP: tablas con kable, cada paso razonado y cada técnica justificada. Python solo para lo que no existe en R (embeddings, tokenizadores); el análisis estadístico, en R. Primer informe: `analisis_dataset/informe/analisis_dataset_estigia.Rmd` (sustituye como referencia a las cifras preliminares de Python).

**D13 · 1 dic 2026 · Banco v1.0 y pesos por perfil.**
El banco es fijo: 12 preguntas de charla y 4 por cada tema técnico (48 en total), las más cercanas al centro de cada tema y sin casi duplicados. La charla lleva más preguntas para que no se repitan en una sesión (una pregunta repetida reutiliza la caché y sale artificialmente rápida). Los perfiles son pesos sobre ese banco: uso real 30 % charla / 70 % técnico; educativo 60 % charla / 40 % técnico (reparto decidido por Antonio). Dentro de lo técnico, peso proporcional al tamaño de cada tema en el dataset. Si los datos reales de junio dicen otra cosa, cambian los pesos, no el banco. Fichero: `analisis_dataset/datos/banco_v1.json`.

**D14 · 1 dic 2026 · Modelo de referencia y longitud de respuesta.**
Se mide Estigia3 (salamandra-estigiaV6-Q5_K_M, sha256 idéntico al de Ollama), el que usa `evaluator.py`; no consta otro modelo en el Drive (Antonio decide asumirlo por ahora). El diseño de la v1.0 no depende del modelo; solo las cifras. Respuesta media con temperatura 0: de 90 (charla, UPV) a 165 tokens (LoRa). Una pregunta de LoRa llega al tope de 300. Coste estimado: ~112 tokens (uso real) y ~103 (educativo) por respuesta, ~12–13 s y ~80 J en la CM5, ~25 respuestas por pase. Los perfiles se diferencian más por el ritmo de llegada que por el coste por respuesta. Nota de calidad: casi todas las respuestas empiezan con "¡Oh, muchacho!".

**D15 · 1 dic 2026 · Parámetros de la v1.0 y tamaño del banco.**
Aprobados por Antonio: system prompt actual congelado por hash; preguntas solo en español (en/ca guardadas para la v2.0); tope de salida 300 tokens; temperatura 0 (producción usa 0,3: limitación anotada); caché fría en la primera pregunta de cada pase y caliente en el resto; metadatos obligatorios de la tarjeta más hash del banco y temperatura ambiente.
Tamaño: **96 preguntas (24 de charla, 8 por tema técnico) × 3 repeticiones**, en lugar de 48 × 3. Números (Estigia3 sobre las 96 respuestas medidas):

| Preguntas | IC 95 % media del perfil | IC 95 % por tema | Duración por modelo (3 rep.) |
|---|---|---|---|
| 48 | ± 11 % | ± 31 % | ≈ 31 min |
| **96** | **± 8 %** | **± 22 %** | **≈ 62 min** |
| 144 | ± 6 % | ± 18 % | ≈ 93 min |

Con 5 repeticiones la duración se multiplica por 1,67. Motivo: la precisión crece con √n, más allá de 8–12 por tema entran preguntas peores, y con temperatura 0 las repeticiones apenas reducen la variación. Se revisará con un modelo mixto en la primera medida en la CM5.

**D16 · 4 dic 2026 · Suite S10_pass integrada en estigia-bench (método v1.0).**
El pase pasa de script suelto a suite del bench (`bench.py`, función `s10_pass`), sobre `backends.py`, así que funcionará también con llama.cpp. `config.yaml` pasa a `method_version: v1.0`: quita S6/S7 (los sustituye S10), añade el bloque `s10` y el sha del banco entra en el `method_hash`. Metadatos nuevos en `meta.json`: `ambient_temp_c` (obligatorio con `--ambient-c`) y `bank_sha`. La fase 0 se reproduce con `config_v1_fase0.yaml`. Probado con el Ollama simulado de `tools/`: perfil uso real 11/11 respuestas servidas; educativo 22/27 (se forma cola y se pierden 5). Cifras del simulador, no de la placa.

**D17 · 4 dic 2026 · S0 revisada (la placa sola: memoria y disco).**
Cuatro cambios, cada uno por un problema real: (1) ancho de banda con 3 procesos (vuelo: el modelo solo tiene 3 núcleos) y con 4 (máximo de la placa); el techo del informe usa el de 3. (2) El techo usa la repetición **mediana**, no la mejor, que lo inflaba. (3) Lectura del disco repetida 3 veces (mediana), porque en la v1.0 el modelo se carga en frío en cada pase. (4) Aviso automático de run contaminado si el ancho de banda (4 procesos, mejor repetición, mismo método que la fase 0) cae más de un 5 % respecto a 12,84 GB/s; sale en la consola y en el informe. Descartado: registrar el gobernador de la CPU (la ficha del sistema ya lo guarda) y medir leyendo el propio modelo (mucho trabajo, poca ganancia). Probado con el simulador.

**D18 · 4 dic 2026 · S1 revisada (consumo en reposo).**
Tres cambios: (1) la temperatura de reposo, referencia de todos los enfriamientos y de la espera entre pases de S10, pasa de una sola lectura a la **mediana del último minuto** en reposo (sin S1, mediana de 10 s al empezar el run). (2) El informe calcula la **energía neta** de cada respuesta: bruta − potencia en reposo con el modelo cargado × duración; es lo que cuesta responder por encima de estar encendido, el dato que necesita Energía. (3) **Aviso** en el informe si la potencia no está calibrada (el PMIC solo ve los raíles de la placa y la energía sale por debajo de la real). Calibrar exige un medidor USB-C: tarea de hardware pendiente. Descartado: medir el estado "servidor apagado", porque en vuelo la CM5 está apagada fuera de los pases, no en reposo. Probado con sensores simulados: neta = bruta − 1,57 W × duración.

**D19 · 4 dic 2026 · S2 revisada (carga del modelo) y carga en frío en S10.**
En vuelo la CM5 se enciende en cada pase, así que **toda carga es en frío** desde la eMMC. Cambios: (1) aviso en el informe si falta la carga en frío (necesita sudo; antes se saltaba en silencio) y, si no se puede vaciar la caché, se salta en vez de etiquetar como fría una carga caliente. (2) Energía de cada carga en el informe. (3) **Fallo corregido en S10**: el pase recargaba el modelo sin vaciar la caché (carga caliente, más rápida que en vuelo); ahora vacía la caché antes de cada pase y, sin sudo, avisa y lo anota (`load_mode`). (4) Opcional, activado: tiempo de arranque del servicio de Ollama (`systemctl restart` hasta que responde), que en vuelo va antes de la carga; si no hay systemd o sudo, se salta sin romper el run. Probado con el simulador y sensores simulados.

**D20 · 4 dic 2026 · S3 revisada (lectura del prompt) y longitud de los prompts sintéticos.**
Problema: en la fase 0, con Estigia3 los prompts sintéticos salían ~2× más largos de lo pedido, y el punto de 2048 rozaba el contexto de 4096 (Ollama recorta sin avisar). Con el tokenizador real de Salamandra se ve que los tokens por número crecen con k (4,0 → 5,1), pero eso no explica el ×2; la causa exacta no se ha podido reproducir sin la placa. Cambios, que afectan a todas las suites con prompts sintéticos (S3, S4, S5, S8, S9): (1) calibración por tramos con 3 puntos (k = 60, 360, 1200) en vez de una recta con 2. (2) **Corrección con el calentamiento**: su longitud real ajusta el prompt antes de las repeticiones válidas; usa el mismo camino que la medida, así que corrige el desvío sea cual sea su causa, y no cuesta peticiones extra. (3) Protección de contexto: un punto que no cabe se salta y se registra, y cualquier medida con prompt + salida ≥ contexto se marca `context_overflow`. Simulación con el tokenizador real de Salamandra: objetivo 2048 → 2047 reales. El punto de 16 no baja de ~28 tokens por el prefijo único (nonce). Sin cambios: contenido sintético, rango de longitudes y repeticiones.

**D21 · 4 dic 2026 · S4 sin cambios; S5 ampliada a 4×4.**
S4 (generación con prompt de 32 y salidas de 16 a 256 tokens): se deja igual. El prompt corto es algo optimista, pero los prompts largos los cubre S5 y el caso real S10, y cambiarlo rompería la comparación con la fase 0. Pendiente con placa: revisar avisos `short_output` con Estigia3. S5 (cuadrícula prompt × respuesta): pasa de 3×3 a **4×4** añadiendo P = 160 (system prompt + pregunta, primera pregunta en frío) y N = 128 (respuesta media de Estigia3 en el banco: 113 tokens). Motivo: la cuadrícula rodeaba la zona de uso real sin pasar por ella, y el modelo predictivo de tiempo y energía tenía que interpolar justo donde más importa. Los 9 puntos antiguos se mantienen (comparables con la fase 0). Coste: ~8 min más por run.

**D22 · 4 dic 2026 · S8 rediseñada: caracterización térmica de la placa.**
La S8 es el peor caso térmico (no el uso real, que mide S10). Cambios: (1) **empieza fría**: espera a la temperatura de reposo; en la fase 0 empezaba caliente tras las otras suites y medía una caída del 10–16 % frente al 25–28 % real. (2) **Calentamiento**: 10 min generando sin parar. (3) **Enfriamiento**: 5 min sin peticiones registrando la temperatura. Las dos curvas son lo que necesita Térmica para su modelo RC (idea 1 del plan v2). (4) **Caída** = último minuto frente a los primeros 30 s desde frío, más el tiempo hasta el throttling. (5) Opcional, activado: **5 ciclos** de 1 min generando / 2 min parada, que dan la temperatura a la que se estabiliza la placa con carga intermitente (~15 min más). El informe añade temperatura de arranque, tiempo hasta throttling, curva de enfriamiento a 0/1/2/5 min y velocidad y pico por ciclo. Compatible con runs antiguos. Probado con una placa simulada que se calienta y se enfría.

**D23 · 4 dic 2026 · S9 revisada: hilos con el núcleo libre ocupado.**
El requisito de vuelo es 3 hilos para el modelo y 1 núcleo libre para el resto del satélite, pero S9 medía con ese núcleo parado. En vuelo estará trabajando y compartiendo la memoria, que es nuestro cuello de botella, así que la cifra con 3 hilos era probablemente optimista. Cambios: (1) variante **3 hilos + 4.º núcleo ocupado** por un proceso que simula al satélite, en dos niveles: `cpu` (solo cálculo) y `mem` (lee memoria y compite por el ancho de banda). Con sudo, el servidor de inferencia se fija a los otros 3 núcleos durante la variante; sin sudo se mide sin fijar y se anota. (2) **Tabla de S9 en el informe**, que antes no salía: tiempo hasta el 1.er token, generación, potencia y energía por respuesta y por token, para ver también si 2 hilos gastan menos generando igual de rápido. En las variantes con carga de fondo la energía incluye la del satélite simulado: se comparan por velocidad. Los niveles de carga son PROVISIONALES hasta saber qué corre de verdad en ese núcleo. Con llama.cpp S9 sigue sin ejecutarse (hilos fijos al arrancar): queda para la migración. Probado con el simulador.

**D24 · 4 dic 2026 · S10 revisada: conversaciones, energía por pase y configuración de Ollama.**
(1) **Tabla de la S10 en el informe**, por perfil: preguntas por pase (y cuántas son continuación), % servidas, perdidas por pase, espera hasta la 1.ª palabra y tiempo total (p50 y p95, medidos desde que llega la pregunta, cola incluida), carga (fría o caliente), energía por pase y temperatura pico. (2) **Energía de cada pase**, integrada desde el encendido hasta LOS. (3) **Configuración de Ollama en los metadatos** (`server_env`, sobre todo `OLLAMA_NUM_PARALLEL`, que decide si las preguntas simultáneas van en cola o a la vez), con aviso si no se puede leer. (4) **Conversaciones** (lo decidido en D4): con probabilidad 0,2 un usuario vuelve a preguntar tras leer la respuesta (tiempo de lectura medio 15 s), hasta 3 turnos, sobre el mismo tema y con el historial incluido. Qué se pregunta se decide con la semilla; cuándo llega depende de cuándo acaba la respuesta anterior. Valores PROVISIONALES: no sabemos aún si en vuelo la gente conversará. Los dos backends (Ollama y llama.cpp) aceptan historial. También se corrige que los dos perfiles usaban la misma semilla. Probado con el simulador: las continuaciones llevan historial y su prompt crece con cada turno.

**D25 · 4 dic 2026 · S11 nueva: varios usuarios a la vez.**
1, 2 y 4 usuarios en lazo cerrado (cada uno vuelve a preguntar en cuanto recibe su respuesta, así siempre hay N preguntas en marcha), 120 s por nivel, preguntas del banco y system prompt en caché. Por nivel: lo que vive cada usuario (espera hasta la 1.ª palabra p50/p95, velocidad de su respuesta) y lo que da la placa (tok/s totales, energía por respuesta = energía del nivel / respuestas). Cola frente a paralelo lo decide `OLLAMA_NUM_PARALLEL`: el bench no toca la configuración del sistema; `tools/ollama_parallel.sh N` (sudo) cambia el modo y `tools/compare_s11.py` compara los dos runs. Hipótesis a comprobar: en paralelo los tok/s totales suben, porque el cuello de botella es la memoria. Las peticiones que se solapan (S10 y S11) ya no suman energía por petición, que contaba los mismos julios varias veces: se da por pase o por nivel. Probado con el simulador (en cola: el total no sube y la espera crece con los usuarios).

**D26 · 4 dic 2026 · Techo físico corregido y README de la v1.0.**
El techo contaba todos los pesos como leídos por token, y Estigia3 salía al 120 % (imposible). Ahora se descuenta la tabla de embeddings de entrada (`token_embd`) cuando la salida es un tensor aparte (Salamandra/Estigia3); si están compartidos (Llama 3.2/Estigiav0), se mantiene. Comprobado con el GGUF de Estigia3: 1.684 MB → 1.324 MB por token, la misma cifra calculada a mano en la fase 0 (techo ≈ 9,5 tok/s, ~95 %). README actualizado con las suites de la v1.0 y cómo lanzarla.

**D27 · 11 dic 2026 · Benchmark del RAG: suite S12 en una v1.1, sin tocar la v1.0.**
Tarjeta "Benchmark del RAG" (Tono + Amany). Banco RAG v1: 37 preguntas (29 de Amany + 8 nuevas: 3 con respuesta y 5 negativas del tema con trampa), cada una con la **cita textual** de su evidencia, comprobada contra el PDF (30/30). La recuperación se puntúa por texto (un fragmento acierta si contiene ≥ 80 % de la cita, en orden), no por el id del fragmento: así el benchmark vale aunque cambie el documento o su troceado. Métricas: hit@k, MRR y recall de evidencia; latencia añadida midiendo la misma pregunta con y sin contexto (pares, orden alternado); en español y en inglés. La calidad de la respuesta (fidelidad al contexto y acierto) la puntúa RAGAS fuera de la placa, con un modelo juez en un PC (`tools/eval_rag.py`), más una revisión manual de 15 respuestas para evaluar RAGAS como herramienta. El RAG de Amany se enchufa con un adaptador de dos métodos (`tools/rag_adapter_template.py`); BM25 queda como recuperador de referencia fijo. Plan aparte (`config_rag.yaml`, método v1.1-rag); el hash del método solo incluye S12 si está configurada, así que los hashes de la v1.0 no cambian.
Hallazgos al construirlo: (1) Amany usó la propuesta FYS de **octubre de 2022**; hay versiones de nov 2022 y nov 2024 con datos distintos (vida orbital, pases, micro del TT&C). Falta decidir qué documentos lleva Estigia. (2) Con BM25 (k = 3), las preguntas en inglés recuperan la evidencia el 87 % de las veces y las mismas en español el 13 %: los documentos están en inglés y los usuarios preguntarán en español. La búsqueda tiene que ser multilingüe (embeddings multilingües o traducir la pregunta).

**D28 · 11 dic 2026 · Desde ahora se mide sin ventilador.**
Decisión del equipo: en vuelo no hay ventilador. De momento la CM5 va además sin disipador (chip al aire), que es el peor caso: en vuelo llevará un disipador aún por definir (preguntar a Térmica). Con el chip al aire la placa llega a 80–85 °C y entra en throttling en cuanto genera de forma continua. Cada run lo dice en `--note`.

**D29 · 11 dic 2026 · Modelos que razonan: opción `--think`.**
Con `qwen3.5:0.8b`, la S10 rápida dio 2 de 29 servidas y el TTFT vacío: el modelo gastaba sus tokens "pensando" y Ollama manda ese razonamiento por un canal aparte (`thinking`), que el bench no contaba. Ahora `--think off` le pide a Ollama que no razone (se guarda en el plan y entra en el hash), y si razona se registra aparte (`thinking_chunks`, `ttft_think_s`); el TTFT sigue siendo el de la primera palabra visible. Comprobado en la CM5: con `--think off` sale TTFT (p50 10,5 s en la S10 rápida).

**Primeras medidas en la CM5 con la v1.1 (11 dic 2026, taller, sin ventilador ni disipador).**
- RAG de Amany (multilingual-e5-small, trozos de 800, k = 3), solo búsqueda, 30 preguntas con evidencia: hit@3 63 % en español y 80 % en inglés (MRR 0,46 y 0,71); búsqueda en 76 ms. Fallan en los dos idiomas DB-07, DB-10, DB-12, DB-15 y FYS-10 (cifras y tablas). Con el contexto el prompt sube a 800–1.100 tokens y la primera palabra tarda 13–33 s; sin RAG, gemma3:1b se alarga hasta 200–300 tokens, así que el tiempo total queda parecido.
- Carga del modelo en frío: unos 8 s (cabe en los 45 s antes de que abra LoRa).
- Fallos corregidos en S12: el warmup usaba la primera pregunta medida (le dejaba la caché hecha y su TTFT salía de 0,12 s); la ruta del RAG con `sudo`; documentos sin preguntas.

**D30 · 11 dic 2026 · "RAG ligero": barrido de variantes para bajar la latencia.**
En la placa, el RAG añade 800–1.100 tokens y la primera palabra tarda 13–33 s; la búsqueda solo 76 ms. El coste está en el tamaño del contexto (mínimo ~16 s a la mejor velocidad de prefill vista, ~63 tok/s) y el calor lo puede doblar. `tools/rag_sweep.py` prueba, solo con la búsqueda, 6 variantes del RAG de Amany (fragmentos de 800 o 400 caracteres, k = 3 o 2, recorte a las frases más parecidas a la pregunta) y mide acierto (hit@k, MRR) frente a tokens de prompt (contados con el modelo real), además de si un umbral de similitud permite saltarse el RAG en las preguntas de charla. Después, solo la variante ganadora se mide completa con la S12.

**D31 · 11 dic 2026 · Térmica provisional: dos escenarios que acotan el vuelo.**
Un contacto de Pedro prepara el disipador y dirá a qué temperatura irá la placa. Mientras tanto se mide en dos escenarios: pesimista, al aire (80–85 °C, con throttling), y realista provisional, con un ventilador PWM en el conector FAN de la IO Board que solo arranca a 70 °C (termostato). Motivo: lo que cambia el rendimiento es pasar o no de unos 80 °C (umbral de throttling); por debajo, la velocidad es casi la misma. 70 °C sale de estimar el chip con disipador entre 65 y 80 °C (ambiente interior estimado de 55–62 °C, más 10–20 °C por ~6–7 W). Pregunta para Térmica: en régimen, con el payload generando, ¿la CM5 queda por debajo de 80 °C? Cuando llegue el dato, se cambia el 70 por el real.

## Ideas descartadas o aplazadas

**X1 · Validar las 10 preguntas actuales y congelar (opción A).**
Descartada: la distribución de longitudes es muy pobre y no sale de ningún análisis del uso real.

**X2 · Construir la v1.0 solo con datos reales (opción C).**
Aplazada a la v2.0: esos datos aún no existen y recogerlos retrasaría el congelado.

**X3 · Usar un simulador de usuarios para descubrir el uso real.**
Descartada para ese fin: es circular, reproduce las suposiciones con que se construye. Sí se usa para ensayar sesiones (D4).

**X4 · Medir todo con ventilador porque el espacio es frío.**
Descartada: en vacío no hay convección, el interior del satélite puede estar a 55–62 °C y en vuelo hay disipadores pasivos. Con ventilador es la cota superior, no el caso de referencia.

**X5 · Usar llama-bench como medida principal en la migración.**
Descartada: no incluye tokenización ni sampling, así que no es comparable con el baseline. Se mide con llama-server por HTTP; llama-bench queda como dato extra.

**X6 · Rehacer todas las suites desde cero.**
Descartada: en sistema y componentes cualquier diseño nuevo mide casi lo mismo, y se perdería la comparación con la fase 0. Se revisan y rediseñan por partes.

## Fallos del benchmark actual (para el apartado de mejoras)

- Preguntas provisionales, no validadas con el Objetivo 2.
- No se registra la temperatura ambiente.
- Sin percentiles altos ni intervalos de confianza.
- El enfriamiento de 60 s impide ver la acumulación térmica real.
- El techo físico cuenta mal los bytes por token cuando los embeddings no se comparten con la salida (Estigia3 al 120 %).
- Lo de 10 frente a 12 tok/s: dos definiciones distintas con el mismo nombre.
