# Conectar Interactive Brokers

Hokma usa los precios en vivo, las velas, la cadena de opciones y tu cuenta de Interactive Brokers (IBKR) a través de IB Gateway, que corre en tu computador. Empieza en **Paper**, sin dinero real.

## Antes de empezar

- Una cuenta de Interactive Brokers a tu nombre.
- Suscripciones de datos de mercado que cubran acciones de EE. UU., opciones y futuros de CME. Sin ellas Hokma dice que no hay datos en vivo de ese símbolo. IBKR cobra esas suscripciones.
- IBKR Mobile con IB Key listo: la aprobación llega a tu celular cuando inicias sesión en IB Gateway.
- Ninguna otra sesión con tu usuario abierta (TWS, web o móvil) mientras Hokma usa IB Gateway.

## Instala IB Gateway

1. En el menú, abre **Conexiones** y busca la tarjeta **Interactive Brokers**.
2. Pulsa **Instalar IB Gateway**.
3. Sigue el instalador y vuelve a Hokma.

Debe verse: "IB Gateway está instalado en este computador."

## Tu cuenta

1. Escribe tu **Usuario de IBKR**.
2. Escribe tu **Número de cuenta**. La cuenta de paper empieza por DU.
3. Pulsa **Guardar**.

Debe verse: "Cuenta ••••1234 guardada", con los últimos cuatro dígitos de tu cuenta. Se guarda en el almacén de credenciales de tu computador.

## Paper o Live

Elige el modo: **Paper (puerto 4002)** o **Live (puerto 4001)**. Hokma empieza en Paper.

Live envía órdenes reales a tu cuenta. Las órdenes siguen encendidas: las apagas en Conexiones, en la tarjeta de la cuenta, y en la pestaña **Bróker** de la mesa.

## Abre IB Gateway y entra

1. Pulsa **Abrir IB Gateway**.
2. Inicia sesión con tu usuario y contraseña de IBKR.
3. Aprueba el inicio de sesión en tu celular.
4. En IB Gateway abre **Configure**, **Settings**, **API**, **Settings**.
5. Marca **Enable ActiveX and Socket Clients**.
6. Desmarca **Read-Only API**.
7. En **Socket port** pon 4002 para Paper o 4001 para Live.
8. En **Trusted IPs** agrega `127.0.0.1`.
9. Pulsa **Apply** y **OK**.

## Prueba

1. Pulsa **Probar con SPY**.

Debe verse: "Datos en vivo recibidos" con el precio de SPY. La tarjeta dice "Conectado a Interactive Brokers (Paper)" con los últimos cuatro dígitos de tu cuenta.

## Si algo falla

- **"IB Gateway no está abierto en este computador."** Ábrelo con **Abrir IB Gateway** e inicia sesión.
- **"IB Gateway está abierto pero Hokma no logra conectarse."** Revisa los pasos de **Configure**, **Settings**, **API**: el puerto debe coincidir con el modo.
- **"IB Gateway está en modo Read-Only API."** Los datos funcionan, pero las órdenes se rechazan. Desmarca **Read-Only API**.
- **"Otra sesión de IBKR con tu usuario se quedó con los datos de mercado."** Deja iniciada solo la de IB Gateway.
- **"Tu cuenta de IBKR no tiene datos en vivo para este símbolo."** Revisa tus suscripciones de datos de mercado en IBKR.
- **"IB Gateway tiene otra cuenta abierta."** Inicia sesión con la cuenta que guardaste.
