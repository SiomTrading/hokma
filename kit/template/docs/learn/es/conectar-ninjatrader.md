# Conectar NinjaTrader

Hokma se conecta a NinjaTrader 8 con un AddOn que corre en tu PC de NinjaTrader. En **Conexiones** aparece como **SiomTrading Futures**, "via NinjaTrader 8". Por ahí llegan los datos y las órdenes de futuros. Nada opera solo: las órdenes se encienden aparte.

## Antes de empezar

- NinjaTrader 8 instalado en tu PC.
- Membresía activa de SiomTrading.

Abre **Conexiones**, busca la tarjeta **SiomTrading Futures**, escribe el **Correo del portal SiomTrading** y la **Contraseña del portal**, y pulsa **Iniciar sesión**. La contraseña no se guarda.

## Crea el token

1. En la tarjeta **SiomTrading Futures**, pulsa **Agregar NinjaTrader**.
2. Ponle un nombre al PC en **Nombre del equipo**.
3. Pulsa **Crear token**.
4. Pulsa **Copiar**.

Debe verse: "Token copiado." El token se muestra una sola vez. Si lo pierdes, crea otro.

## Descarga el AddOn

1. En la misma tarjeta, pulsa **Descargar AddOn**.

Debe verse: "Guardado en" y la ruta de tu carpeta de Descargas, con el archivo `Hokma-NT8-AddOn.zip`. Si falta `Newtonsoft.Json.dll`, Hokma lo copia a `Documentos\NinjaTrader 8\bin\Custom` por ti. Si no puede, te dice de dónde copiarlo.

## Impórtalo en NinjaTrader

1. Si ya tenías el AddOn en archivos sueltos, cierra NinjaTrader y borra la carpeta `Documents\NinjaTrader 8\bin\Custom\AddOns\HKHokma`. Luego vuelve a abrir NinjaTrader.
2. En NinjaTrader abre **Tools**, **Import**, **NinjaScript Add-On**.
3. Elige el zip `Hokma-NT8-AddOn.zip`.

Lo importas una sola vez.

## Pega el token

1. En NinjaTrader abre **New**, **Hokma**.
2. Pega el token.
3. Pulsa **Conectar**.

## Permite la red

Si tu sistema pregunta por el firewall, permite Hokma en redes privadas.

El AddOn escucha en `127.0.0.1`, es decir, solo en tu PC. Si NinjaTrader corre en otro PC, enciende **Permitir otros PCs** en la tarjeta, escribe sus IPs en **IPs permitidas** y pulsa **Aplicar**.

## Verifica

Debe verse en la tarjeta: "NinjaTrader conectado · N cuentas" y, en tu PC, "Conectado desde" con su IP.

## Si algo falla

- **"AddOn desactualizado. Descarga el AddOn nuevo."** Pulsa **Descargar AddOn** e impórtalo otra vez.
- **"El puerto está ocupado por otro programa."** Ciérralo y reinicia Hokma.
- **"Sin membresía activa".** Revisa tu membresía de SiomTrading.
- **"Inicia sesión en SiomTrading".** Inicia sesión en la tarjeta con tu correo y contraseña del portal.
- **"Nunca conectado".** Revisa que pegaste el token en **New**, **Hokma** y que pulsaste **Conectar**.
