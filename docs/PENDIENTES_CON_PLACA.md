# Pendientes para cuando tengamos la placa (CM5)

Cosas del benchmark v1.0 que solo se pueden comprobar o ajustar midiendo en la CM5.
Se marca cada una al hacerla y, si cambia algo, se apunta la decisión en DECISIONES.md.

## Antes del primer run
- [ ] Lanzar siempre con `sudo` (carga en frío, lectura del disco y arranque de Ollama lo necesitan).
- [ ] Calibrar la potencia con un medidor USB-C: medir a la vez PMIC y medidor en reposo y en carga,
      ajustar `power.calib_a` y `calib_b` en config.yaml (S1, D18).
- [ ] Apuntar la temperatura de la sala en cada run (`--ambient-c`).

## Comprobaciones por suite
- [ ] S0: confirmar que el ancho de banda con 4 procesos sigue en ~12,84 GB/s; si la placa o el SO
      cambiaron, actualizar `membw_ref_gbps` (D17).
- [ ] S0: ver cuánto difiere el techo con 3 procesos frente a 4.
- [ ] S2: medir el arranque del servicio de Ollama y la carga en frío; comprobar que caben antes de
      que abra LoRa (45 s tras el encendido, según el ConOps) (D19).
- [ ] S3: comprobar que la longitud real de los prompts sale ya cerca de la pedida con Estigia3 y buscar
      la causa del ×2 de la fase 0 (D20).
- [ ] S4: revisar si aparecen avisos `short_output` con Estigia3 (el modelo deja de contar antes de N);
      si aparecen, ajustar el prompt sintético.
- [ ] S8: comprobar si 10 min bastan para llegar al régimen estable sin ventilador; si no, alargar.
- [ ] S8: pasar las curvas de calentamiento y enfriamiento a Térmica para su modelo RC.
- [ ] S9: preguntar al equipo del ordenador de a bordo qué corre en el núcleo libre y ajustar la carga de fondo (`s9.background`).
- [ ] S9: con llama.cpp los hilos se fijan al arrancar el servidor: adaptar S9 en la migración.
- [ ] S10: primer run real de los dos perfiles; revisar respuestas perdidas, colas y temperatura.
- [ ] S10: validar el ritmo de llegada de preguntas (20 s uso real, 12 s educativo, provisionales).
- [ ] S10: fijar `OLLAMA_NUM_PARALLEL` en el servicio de Ollama de la CM5 con el valor de vuelo (D24).
- [ ] S10: validar si en vuelo habrá conversaciones y con qué frecuencia (ahora 20 %, provisional).
- [ ] S10: comprobar que la carga en frío entre pases funciona (`load_mode: cold`).

## Después del primer run
- [ ] Estimar con un modelo mixto cuánta variación viene de las repeticiones y cuánta de las preguntas,
      para confirmar las 3 repeticiones (D15).

## S12 · RAG (v1.1)
- Enchufar el RAG de Amany: copiar `tools/rag_adapter_template.py` a `rag_adapter.py`, rellenar `index` y `search`, y poner `retriever: "rag_adapter:AmanyRAG"` en `config_rag.yaml`.
- Copiar los PDF a `rag_docs/` (no van en git) y confirmar con Amany qué versión de la FYS lleva Estigia.
- Primera ejecución en la CM5: `sudo python bench.py run --plan config_rag.yaml --model <modelo> --ambient-c <T>` (unos 45–60 min).
- Elegir el modelo juez para RAGAS (en un PC, mucho mayor que el de Estigia, siempre el mismo) y pasar `tools/eval_rag.py`.
- Revisión manual de las 15 respuestas de `s12_manual_review.csv` para evaluar RAGAS.
- Ver si el k y el tamaño de fragmento de Amany caben en el contexto (cada fragmento suma unos 230 tokens de prompt).

## Abiertos tras el taller del 11 dic
- Qwen3.5: `prompt_length_out_of_tolerance` en S4/S8 (la plantilla de chat de Qwen añade tokens); revisar la calibración de prompts para este modelo.
- Decidir con Amany si Estigia razonará (`think`) o no, y medir el caso elegido.
- Disipador de vuelo (Térmica) y repetir con él.

## Hallazgos del 12 dic 2026 (noche) — sin decisiones tomadas

- **Qwen3.5-0.8B escribe la mitad de rápido en chat.** S4/S5/S8 (prompt raw): 11,7 tok/s. S10/S11 (plantilla de chat + system prompt): 6,5 tok/s, con ITL p50 de 244 ms. Gemma3:1b no lo muestra (S12 en chat: 15,1 tok/s). Las cifras de chat son las realistas para el pase. Prueba preparada: `tools/chat_vs_raw.py` (~10 min por modelo, con la placa libre).
- **S10 con qwen0.8b: 18 peticiones con timeout** (read timeout 900 s) por la cola del pase sobrecargado (wait p50 87 s, 45 % servidas en uso real, 22 % en educativo). No es un fallo del bench; sí conviene que el pase descarte peticiones tras la pérdida de señal en vez de esperar 900 s (decisión pendiente).
- **El run S12 tarda ~3 h** porque el bench espera a que la placa se enfríe antes de cada petición (cooldown). El `temp_start_c` ~40 °C de S12 es el de después del enfriamiento: correcto.
- **El dashboard de Pedro** espera S6/S7 (método v0). Con v1.0 muestra "This run has no reference scenario" y no enseña S10/S11/S12, y la etiqueta del run no incluye el modelo. Hay que hablarlo con Pedro (es su herramienta).
- **RAGAS 0.4.4 manda telemetría** a t.explodinggradients.com: `tools/eval_rag.py` ahora la desactiva (`RAGAS_DO_NOT_TRACK`). Fontanería probada con un juez simulado: 88 preguntas → 388 llamadas al juez (~4,4 por pregunta).

## Prueba de contenido (13 dic 2026, `tools/chat_vs_raw.py`, 3 rep., 200 tokens, think off)
| Modelo | contando "1, 2, 3…" | pregunta real (raw) | template | chat | chat + system |
|---|---|---|---|---|---|
| qwen3.5:0.8b | 12,16 | 7,71 | 7,22 | 7,18 | 6,82 |
| gemma3:1b | 15,12 | 15,21 | — | — | — |
- La "lentitud en chat" de Qwen 0.8B **no es del chat de Ollama**: su velocidad depende del contenido (texto predecible = mucho más rápido). Llama.cpp no lo arreglaría.
- **Las suites sintéticas (S3/S4/S5/S8/S9) sobreestiman la escritura de Qwen 0.8B en ~58 %.** La cifra real es la de chat (S10/S11). Gemma no se ve afectada.
- **Decisión de método pendiente (D32, proponer a Pedro):** usar texto realista en las suites de generación, o declarar S10 como la velocidad de referencia.
