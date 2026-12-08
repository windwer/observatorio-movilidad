# Gestión de datos e incorporación provincial · plan de ejecución

Actualizado: 08/12/2026. Es una hoja de ruta; no declara implementadas sus fases.

## Arquitectura que se conserva

FastAPI y el mapa actual; SQLite de consulta; SQLite de estado separado;
trabajadores fuera del proceso web; originales NAP conservados; staging;
release inmutable con manifiesto, activación coordinada y rollback.
Sin nuevo microservicio HTTP, Redis ni migración de base de datos por defecto.
PostgreSQL/PostGIS sólo se evaluará si una medición representativa demuestra
una limitación que no se resuelva con ámbito, índices y preparación.

La administración se ejecutará en una instancia local de staging, con su propio
`OBS_STATE_DB`, reutilizando la implementación de cola/trabajador existente.
El trabajador del visor no debe consumir trabajos de importación de staging.
Un único escritor por staging; el visor continúa leyendo la release anterior.

## 0. Reconciliar originales y cerrar el inventario

- Alcance: los 20 conjuntos seleccionados; publicaciones desde 01/01/2023
  hasta el corte de inventario 30/10/2026. No incorporar otros conjuntos por
  mera coincidencia de nombre ni ampliar automáticamente el corte a hoy.
- Corte de inventario: 30/10/2026; 5.589 publicaciones previstas en los 20
  conjuntos. El último resumen disponible de descarga indica 5.574 completos y
  15 fallidos. Sigue incompleta; debe reconciliarse antes de importación.
- Reconciliar inventario, SQLite de descargas y archivos físicos; comprobar
  huella, CRC, tablas y procedencia. Clasificar fallos y reintentar los recuperables.
- Crear estados pendientes para todas las publicaciones, no sólo las intentadas.
  Añadir pausa/reanudación, bloqueo contra dos ejecuciones, límites de peticiones,
  respeto de Retry-After y parada temprana ante fallo de autorización/esquema.
- Salida: inventario por conjunto/año con completos, pendientes y errores.
  Nunca presentar un lote parcial como histórico completo.

## 1. Catálogo estable y migraciones compatibles

- Relacionar fuente NAP, conjunto, publicación y operador interno. Conjunto,
  organización y operador/agency GTFS no son necesariamente equivalentes.
- Conservar los códigos actuales de los cuatro operadores ya integrados.
  Nombres visibles editables aparte; inicialmente mantener nombres oficiales.
- Registrar ID de fichero, fecha publicada, fecha descargada, formato, huella,
  ruta interna y estado. No guardar clave ni URL firmada en estos registros.
- Mantener referencias distintas a publicaciones aunque compartan contenido;
  deduplicar bytes sólo cuando la huella coincida, sin borrar la procedencia.
- Migración versionada y comprobación de compatibilidad de la release anterior.

## 2. Plan de carga revisable, todavía sin escribir datos de consulta

- Selección: varios conjuntos/operadores, fechas, años y modo: todas las
  publicaciones / novedades pendientes / última disponible por conjunto.
- Aplicar las fechas de publicación a esa selección. La fecha de descarga
  nunca reemplaza una fecha histórica desconocida.
- Generar un manifiesto inmutable del plan con selección, corte, huellas,
  política territorial y versión de las reglas; devolver su identificador.
- Mostrar conteos, ya incorporados, faltantes, tamaño conocido y estimación de
  espacio de trabajo. Estimar duración sólo tras medir un piloto.
- Ausencia de publicaciones no equivale a ausencia de servicio. Si el inicio
  de 2023 necesita una publicación anterior, señalar el hueco; no ampliar el
  periodo autorizado sin explicarlo ni inventar una fecha de publicación.

## 3. Importación por lotes y procedencia temporal

- Adaptar `import_sources.py` para consumir planes y registrar un resultado
  durable por publicación. Actualmente limita un manifiesto a 1.000 entradas:
  particionar el plan, no eliminar ese límite para cargar 5.589 de golpe.
- Transacción atómica por archivo; lotes pequeños configurables; checkpoint
  entre archivos. Cancelación termina el trabajo sin dejar una publicación parcial.
- Reanudación idempotente por fuente/publicación/huella y reglas de importación.
  Un cambio de reglas requiere reprocesamiento explícito.
- Registrar errores, cuarentena y progreso después de cada archivo. Probar
  interrupción, reintento y falta de disco; nada se activa automáticamente.
- Distinguir publicación, captura y calendario del servicio. No inferir
  vigencia del servicio sólo a partir de la siguiente publicación del NAP.
  Revisar `engine.pick_version`: aplicar intervalos de publicación acreditados
  cuando existan y conservar el etiquetado de retrospectivo/fuente insuficiente.

## 4. Preparación territorial antes de importar redes grandes

- Usar la geometría provincial existente. Identificar paradas dentro de
  Gipuzkoa y expediciones que atiendan al menos una, con política documentada
  para estaciones limítrofes y coordenadas imprecisas.
- Conservar las paradas ordenadas, horarios y geometrías necesarios de esas
  expediciones; no cortar una línea arbitrariamente en la frontera provincial.
- Mantener ZIP original intacto; identificar y versionar cualquier subconjunto
  derivado y su relación con la fuente. Evitar huérfanos de servicios y shapes.
- Detectar fuentes solapadas (operador, red o concesión), sin fusionar sólo por
  nombres ni sumar doble oferta. Publicar ambigüedades para revisión.
- Revisar el filtro E1/E2 actualmente configurado: la ampliación se basará en
  servicio territorial comprobado, no en asumir que el filtro antiguo es exhaustivo.

## 5. Piloto medido antes del lote completo

- Dbus y un urbano pequeño: primeras pruebas de catálogo, estados y reanudación.
- Cercanías y Euskotren: incluirlos antes de aprobar el diseño de volumen.
- Medir tiempo y disco por importación, tamaño resultante, memoria máxima,
  índices y coste de consultas. Extrapolaciones claramente etiquetadas.
- Comparar una muestra con los ZIP originales: calendarios, excepciones,
  noches, primera/última salida, servicios y trazabilidad por fecha.
- Puerta: no iniciar todo el histórico si la estimación rebasa el espacio
  disponible o el piloto altera resultados o degrada el visor.

## 6. Preparación de consultas y mapa

- Reutilizar resúmenes de expediciones, índices y cachés existentes. Materializar
  indicadores repetidos donde las mediciones lo justifiquen.
- Seleccionar una versión por operador/fecha sin enviar todo el histórico.
- Geometría resumida según zoom; límite de respuesta y detalle de línea/parada
  bajo demanda. Adoptar teselas vectoriales sólo si el payload medido lo exige.
- Precálculo de accesibilidad por coordenada y perfil/red/población; conservar
  resultados compatibles cuando sólo cambie el horario.
- La cobertura de línea debe deduplicar unidades poblacionales, no sumar
  habitantes de cada parada. El grosor dibujado no modifica la población.

## 7. Pantalla local de gestión de datos

- Administración protegida, fuera del visor público y de su arranque normal.
- Controles: operadores/conjuntos múltiples, intervalo, modo y ámbito provincial.
- Acciones: revisar selección -> preparar carga -> validar -> activar release.
- Tabla por conjunto/año y progreso por etapa, con mensajes de error, pausa,
  reanudación y descarga del informe. No simular un porcentaje total sin conocer
  el coste de las etapas ni bloquear la pantalla mientras calcula.
- El navegador envía IDs y filtros; no sube ni procesa gigabytes de ZIP y no
  recibe rutas arbitrarias del servidor ni credenciales del NAP.
- API administrativa reutiliza permisos y cola: planificar, consultar plan,
  ejecutar lote, consultar estado, cancelar y solicitar activación validada.

## 8. Validar, activar y actualizar de forma incremental

- Reutilizar `data_release.py`, `release_manager.py` y el precálculo existentes.
- Incluir plan, catálogo, reglas territoriales/temporales y métodos en el manifiesto.
- Validar integridad, población de referencia, ámbito, disponibilidad temporal y
  fuentes. Probar arranque, respaldo, restauración y rollback.
- Conservar la versión anterior durante la preparación. Activación con breve
  reinicio coordinado, sin prometer despliegue sin interrupción.
- Después, conectar detección de novedades y programador local: inventariar,
  descargar, validar y proponer una carga incremental. No activación silenciosa.

## Criterios de aceptación

- Nuevos operadores seleccionables y mapeables; versión y fechas visibles correctas.
- Histórico faltante y errores visibles; repetir un plan no duplica sus publicaciones.
- Comparación y población equivalentes a muestras independientes verificadas.
- Objetivos iniciales: filtros habituales p95 <1 s, mapa de selección <2 s,
  cobertura preparada <1 s, con 20 sesiones y datos representativos. Son
  objetivos por verificar, no resultados ya obtenidos.
- Incluir arranque frío y parada sin precálculo: respuesta de trabajo encolado
  rápida, sin reconstruir el grafo dentro de esa petición web.
- Repetir carga HTTP pendiente de v1.3.0, prueba asíncrona y ensayo Docker/Caddy
  antes de declarar preparada una futura publicación web.

Orden: 0 -> 1 -> 2 -> 3/4 -> 5 -> 6 -> 7 -> 8. La interfaz se construye sobre
contratos y lotes ya probados; no se usa como sustituto del motor de importación.

