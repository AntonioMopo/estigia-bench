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
