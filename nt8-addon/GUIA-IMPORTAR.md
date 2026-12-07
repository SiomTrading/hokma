# Instalar el AddOn Hokma en NinjaTrader 8

Esta guía es para ti, sin terminal ni PowerShell. Solo ratón y teclado. Toma unos 5 minutos.

## Lo que necesitas

- NinjaTrader 8 instalado en este PC.
- Hokma instalado y abierto en este mismo PC.
- El archivo **Hokma-NT8-AddOn.zip** (sin descomprimir). Lo bajas desde Hokma, en **Conexiones > NinjaTrader 8 > Descargar AddOn Hokma**. Queda en la carpeta Descargas.

## Paso 1. Importar

1. Abre NinjaTrader 8.
2. En la ventana principal (Control Center) abre el menú **Tools** (Herramientas).
3. Elige **Import** y luego **NinjaScript Add-On...**
4. Busca el archivo **Hokma-NT8-AddOn.zip** en Descargas y pulsa **Abrir**.
5. NinjaTrader muestra una lista de lo que va a importar. Pulsa **Import** (Importar).
6. Debe salir un mensaje de que se importó bien. Pulsa **OK**.
7. Si NinjaTrader pide reiniciar, ciérralo del todo y ábrelo otra vez.

## Paso 2. Abrir Hokma dentro de NinjaTrader

1. En el Control Center abre el menú **New** (Nuevo).
2. Verás una opción nueva que dice **Hokma**. Púlsala.
3. Se abre una ventana. Esto es lo que puede decir arriba:

| Lo que dice | Qué significa | Qué haces |
|---|---|---|
| **Sin emparejar con Hokma**, una huella (tres grupos de 4 letras y números) y una casilla apagada | Es la primera vez en este PC | Sigue los pasos de "Emparejar con Hokma" aquí abajo. Se hace una sola vez. |
| **Buscando Hokma** | NinjaTrader no encuentra a Hokma | Abre Hokma en este PC y espera unos segundos. |
| **Conectando con Hokma** | Está verificando la conexión | Espera. |
| **Conectado a Hokma, licencia activa** | Todo listo | Nada. Ya puedes pedir órdenes desde el chat de Hokma. |
| **Conectado a Hokma, sin licencia activa** | Falta la membresía o venció | Abre Hokma, entra a Conexiones, NinjaTrader e inicia sesión con tu cuenta de SiomTrading. |
| **AddOn Hokma desactualizado** | Hay una versión nueva | Actualiza el AddOn Hokma desde Hokma > Conexiones: baja el zip nuevo y repite el Paso 1. |
| **Hokma desactivado** | Hokma está desactivado para esta versión | Actualiza el AddOn Hokma desde Hokma > Conexiones. Mientras tanto, NinjaTrader sigue normal. |
| **Hokma sin configurar** | Esta versión del AddOn viene incompleta | Baja de nuevo el zip desde Hokma. Si sigue igual, avisa. |

Puedes cerrar la ventana de Hokma. El AddOn sigue funcionando mientras NinjaTrader esté abierto.

## Emparejar con Hokma (una sola vez)

1. En Hokma, entra a **Conexiones > NinjaTrader** y pulsa **Emparejar**. Hokma muestra un **código de 8 caracteres** (letras y números) y una **huella** de tres grupos, por ejemplo `1413-70CE-A3BE`. El código dura 5 minutos.
2. Cuando Hokma diga que un AddOn quiere emparejar, **compara su huella con la que ves arriba en la ventana de NinjaTrader**. Si son iguales, pulsa **Confirmar** en Hokma. Si son distintas, pulsa **Rechazar**.
3. Al confirmar, la casilla de la ventana de NinjaTrader se enciende. Escribe ahí el código de 8 caracteres que muestra Hokma y pulsa **Emparejar**.
4. Cuando salga **Conectado a Hokma**, ya quedó. No se repite.

Cosas que pueden salir:

- **La casilla sigue apagada:** falta que confirmes la huella en Hokma. Hazlo y espera unos segundos.
- **"Hokma está esperando otro emparejamiento; pulsa Nuevo código en Hokma":** había un emparejamiento a medias. En Hokma pulsa **Nuevo código** y empieza otra vez.
- **"Código incorrecto o vencido; pide uno nuevo en Hokma":** cada código vale **un solo intento**. Pide uno nuevo en Hokma (**Nuevo código**) y espera lo que indique la ventana: 30 segundos, luego 2 minutos, 10 minutos y 1 hora si vuelves a fallar. Con 3 fallos en una hora, el AddOn espera una hora.
- **El código venció (pasaron 5 minutos):** pide uno nuevo en Hokma.

## Paso 3. Comprobar que funciona

1. En Hokma, en Conexiones, NinjaTrader, debe aparecer el AddOn conectado y tus cuentas (solo se ven los últimos 4 caracteres de cada una).
2. En la ventana de Hokma de NinjaTrader debe verse el nombre de tus cuentas en **Cuentas que Hokma ve**.

## Si NinjaTrader muestra errores o pide compilar

1. En el Control Center abre **New > NinjaScript Editor**.
2. Con el editor abierto pulsa la tecla **F5** (compilar).
3. Si no hay mensajes en rojo, cierra el editor y vuelve a abrir **New > Hokma**.
4. Si aparecen mensajes en rojo: **no cambies nada**. Haz una captura de pantalla de la ventana de errores completa y envíala. No hace falta que entiendas el error.

## Si la importación no funciona (plan B, solo con el Explorador de archivos)

1. Abre el Explorador de archivos de Windows y ve a **Documentos > NinjaTrader 8**.
2. Haz clic derecho sobre **Hokma-NT8-AddOn.zip**, elige **Extraer todo...**, y en destino escribe la ruta de la carpeta **Documentos\NinjaTrader 8**. Pulsa **Extraer**.
3. Si Windows pregunta si quiere mezclar carpetas o reemplazar archivos, elige **Sí** o **Reemplazar**.
4. Vuelve a NinjaTrader, abre **New > NinjaScript Editor** y pulsa **F5**.
5. Abre **New > Hokma**.

(El zip trae adentro la carpeta bin\Custom\AddOns\HKHokma; al extraerlo ahí queda en su lugar. Puede aparecer un archivo suelto llamado Info.xml: no estorba.)

## Cómo reiniciar

- **Reiniciar solo el AddOn:** cierra la ventana de Hokma de NinjaTrader y ábrela de nuevo desde **New > Hokma**. Si sigue sin conectar, cierra NinjaTrader del todo (**File > Exit**) y ábrelo otra vez.
- **Reiniciar Hokma:** ciérralo y ábrelo. El AddOn lo vuelve a encontrar solo en unos segundos.
- **Emparejar de nuevo** (solo si Hokma te lo pide): cierra NinjaTrader, borra la carpeta **Hokma** que está dentro de **Documentos > NinjaTrader 8**, abre NinjaTrader y repite los pasos de "Emparejar con Hokma".
- **Si dice "Código incorrecto o vencido":** en Hokma pulsa **Nuevo código**, confirma la huella otra vez y escribe el código nuevo cuando la ventana deje de pedir espera.

## Actualizar a una versión nueva

1. Baja el zip nuevo desde Hokma.
2. Repite el Paso 1. Si NinjaTrader pregunta si reemplaza archivos, di que sí.
3. Si venías de una versión anterior al prefijo HK, o si aparece un error de "tipo duplicado": cierra NinjaTrader, borra la carpeta **Hokma** (la vieja) y la carpeta **HKHokma** dentro de **Documentos > NinjaTrader 8 > bin > Custom > AddOns**, abre NinjaTrader y vuelve a importar. Tus otros AddOns e indicadores no se tocan: los archivos de Hokma empiezan todos por HK.

## Lo que el AddOn nunca hace

- No abre ningún puerto en tu PC: es él quien llama a Hokma, y solo dentro de este mismo PC.
- No guarda tu contraseña. Guarda el emparejamiento y la licencia cifrados con tu usuario de Windows.
- Si Hokma o el AddOn se cierran, NinjaTrader sigue operando normal.
