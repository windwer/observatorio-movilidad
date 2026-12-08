# Observatorio de Movilidad · Gipuzkoa

Visor reproducible para analizar red, oferta y accesibilidad peatonal de
Irunbus, Ekialdebus, Euskotren (líneas ferroviarias E1/E2) y Errenteria bus
urbano, con histórico GTFS local y referencia poblacional Eustat 2025. La entrega corresponde al paquete histórico `v1` y a la aplicación
`v1.3.0`; mantiene la fase de
Product Review: los horarios GTFS describen oferta programada, no prueban por sí
solos el servicio prestado.

## Qué contiene este repositorio

Las optimizaciones y las mediciones de esta versión se detallan en
[PERFORMANCE_V1.2.0.md](PERFORMANCE_V1.2.0.md). Las correcciones posteriores y su validación se documentan en [VALIDACION_V1.3.0.md](VALIDACION_V1.3.0.md).

- Código del visor, motor de red, isócronas y métricas de línea.
- Catálogo seleccionable de las cuatro redes del ámbito; el mapa combinado
  histórico conserva el par de autobuses original y las nuevas redes se
  consultan de forma independiente.
- Red peatonal OSM provincial y trazabilidad de las importaciones históricas.
- Tabla y metadatos Eustat 2025 para los 88 municipios de Gipuzkoa: 544
  secciones y 724.797 habitantes de referencia.
- Cola persistente y proceso separado para análisis geográficos costosos.
- Pruebas y un flujo de QA para lógica GTFS, seguridad, releases y referencia
  poblacional.

El histórico completo conserva 160 cortes GTFS (80 Irunbus y 80 Ekialdebus), la
base SQLite y los archivos originales descargados. La base de ejecución incluye
además las instantáneas actuales de Euskotren E1/E2 y Errenteria bus urbano
capturadas el 21/10/2026. Esos archivos no se incluyen
en el commit de GitHub: la base ronda 2 GB y un ZIP completo supera el límite
normal de archivos de GitHub. Se mantienen en el paquete histórico v1 y se
preparan localmente con el script incluido.

## Preparar los datos históricos

Desde PowerShell, en la raíz del repositorio:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\prepare_runtime_data.ps1 `
  -PackagePath "C:\ruta\al\paquete\Observatorio_Movilidad_historico_completo_v1_20261020.zip"
```

`PackagePath` también puede ser la carpeta ya descomprimida. El script copia la
base, los originales GTFS, los informes de importación y la red peatonal. Luego
ejecuta `EJECUTAR_OBSERVATORIO_HISTORICO_v1.bat`; se crea el entorno virtual,
se instalan las dependencias y se abre el visor en el puerto 8870.

## Población y cobertura

La población Eustat incluida es una referencia territorial provincial validada.
El visor cruza las 544 secciones censales 2025 con la red peatonal OSM provincial
y la isócrona de red para mostrar una estimación de población objetivo,
deduplicada entre paradas. La población de cada sección se reparte sobre
anclajes deterministas de la red peatonal; el grosor del polígono dibujado no
cambia el resultado. La superficie sólo sigue tramos peatonales alcanzables y
no usa una envolvente radial que atraviese campos o manzanas.

## Ejecución local optimizada

La aplicación y los datos son artefactos separados. `data_release.py build`
crea una copia SQLite consistente, cartografía, anclajes y un manifiesto SHA-256;
`validate` comprueba el paquete y `restore` ensaya su recuperación. Para probar
el despliegue local aislado, usa `docker compose -f compose.yaml -f
compose.local.yaml up --build`; sólo expone `127.0.0.1:8873` y no activa Caddy.

Para cargar nuevos datos sin modificar la versión consultada, activar una
release local, volver a la anterior y recuperar copias, sigue
[OPERACION_LOCAL.md](OPERACION_LOCAL.md). La ejecución con contenedores de
v1.3.0 permanece pendiente de ensayo real; no se infiere de la configuración.

## Inventario y descarga histórica de NAP

El acceso a NAP es una herramienta local de adquisición; no se ejecuta al abrir
el visor ni importa publicaciones a la base de consulta. La clave se lee sólo
desde la variable de entorno `NAP_API_KEY`: no la guardes en el repositorio, en
el inventario ni junto a los ZIP. La selección actual cubre conjuntos urbanos,
Lurraldebus, AUIF/Irunbus, DBUS, Cercanías Renfe y Euskotren.

```powershell
$secureKey = Read-Host -AsSecureString "Clave API de NAP"
$keyPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
try { $env:NAP_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($keyPointer) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($keyPointer) }
python .\scripts\nap_inventory.py --output ..\..\outputs\nap_gipuzkoa_2023_2026
python .\scripts\nap_download.py `
  --inventory ..\..\outputs\nap_gipuzkoa_2023_2026\inventory.json `
  --output ..\..\outputs\nap_descargas_2023_2026 --workers 3
Remove-Item Env:\NAP_API_KEY
```

El inventario sólo incluye publicaciones fechadas desde 2023 hasta la fecha de
ejecución. La descarga es reanudable, verifica ZIP/CRC y las tablas GTFS básicas,
y mantiene huellas y errores en una base SQLite local. Los ZIP originales y el
estado de descarga no se suben a GitHub ni se importan automáticamente; reconcilia
los fallos y revisa el plan de carga antes de preparar una nueva release.

La API diferencia `/api/health` (proceso vivo) de `/api/ready` (datos listos),
separa lectura pública de administración, aplica límites de peticiones y ofrece
métricas restringidas. Las importaciones se desactivan cuando la release se
monta como inmutable.

## Alcance y límites

- No hay conexión a APIs de transporte Transitland. La descarga manual de GTFS actuales de Irunbus/Ekialdebus utiliza un espejo estático Transitland identificado como tal; los históricos locales no dependen de él.
- La disponibilidad de un feed GTFS no equivale a servicio observado.
- Los datos históricos son snapshots fechados y se preservan sin deduplicar
  contenidos idénticos capturados en fechas distintas.

## Licencia y fuentes

Consulta las notas de integración y los archivos de referencia en
`data/references/` antes de redistribuir datos de terceros. Las fuentes y
condiciones de uso deben mantenerse junto con cada snapshot.

