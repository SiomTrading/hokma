# Export final del AddOn Hokma (patrón ADR-054, Agile.NET)

El zip de fuentes que arma `build_zip.py` sirve para la clase y para pruebas. La versión final para alumnos se exporta desde NinjaTrader con Agile.NET, igual que Gamma (ADR-054). Pasos:

1. **Llave del portal.** Antes de todo, en `HKHokma/HKSecurity/HKPortalKey.cs` pon la llave pública de producción (`HOKMA_PORTAL_KID`, `HOKMA_PORTAL_PUBLIC_N`, `HOKMA_PORTAL_PUBLIC_E`; el kid debe ser el `HOKMA_PASS_KID` del portal). Se puede generar desde un PEM: `python build_zip.py --portal-public-pem llave.pem` escribe las constantes dentro del zip. Para el export hay que ponerlas a mano en el archivo.
2. **Versión.** Sube `HKAddonVersion.Current` en `HKHokma/HKVersion.cs` si cambió algo. Es la única constante de versión.
3. **Carpetas dentro del editor.** En NinjaTrader abre el editor de NinjaScript, clic derecho sobre **AddOns** y **New Folder** para `Hokma`, y dentro de ella `Security`, `Transport`, `Model`, `Connection`, `Broker`, `Market`, `UI`. Las carpetas creadas desde el Explorador de Windows compilan, pero **no entran al export**.
4. **Archivos.** Importa o pega cada `.cs` en su carpeta (los mismos nombres y rutas que en `nt8-addon/HKHokma/`; `HKHokmaAddOn.cs` y `HKVersion.cs` van en la raíz de `AddOns/HKHokma`).
5. **Compilar.** F5. Debe terminar sin errores ni advertencias nuevas.
6. **Exportar.** Control Center > **Tools > Export > NinjaScript Add-On...**
   - Selecciona el AddOn **HKHokmaAddOn** y todas las clases de las carpetas de HKHokma.
   - Marca la protección con **Agile.NET** (ofuscación) como en Gamma.
   - Nombre: `Hokma-NT8-AddOn`, versión la de `HKVersion.cs`.
7. **Probar la importación** en un NinjaTrader limpio (sin las fuentes): Tools > Import > NinjaScript Add-On. Debe aparecer **New > Hokma** y la ventana debe mostrar **Sin emparejar con Hokma** o **Buscando Hokma**.
8. **Entregar.** Reemplaza el zip dentro del paquete de Hokma (el que sirve el botón **Descargar AddOn Hokma**) y confirma que el SHA-256 coincide con el del archivo exportado.

Comprobaciones antes de entregar: ninguna referencia a la llave de pruebas, `HKPortalKey.IsPlaceholder` en falso (la ventana no dice **Hokma sin configurar**), y una importación sobre una instalación anterior sin errores de tipo duplicado.
