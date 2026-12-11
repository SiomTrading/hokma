# Bróker y capital

En la pestaña **Bróker** del Fondo manejas las cuentas. Cada mesa trabaja con una cuenta, y esa cuenta le da su capital. El bróker incluido con Hokma usa los precios reales de tus conexiones y cobra comisión y deslizamiento en cada operación.
## Ver el bróker y sus costos

1. En **Mesas de dinero**, abre la pestaña **Bróker**.
2. Mira **Brókers conectados**: el que dice **Incluido con Hokma**.

Debe verse: la **Comisión** (sobre el valor de cada operación) y el **Deslizamiento** (en contra tuyo: compras más caro, vendes más barato). Se miden en puntos base. 100 puntos base son 1%.

Para cambiarlos pulsa **Editar costos**, ajusta y pulsa **Guardar**.

## Crear una cuenta

1. En la pestaña **Bróker**, pulsa **Nueva cuenta**. Si no tienes ninguna, pulsa **Crea tu primera cuenta**.
2. Elige el **Bróker**.
3. Escribe el **Nombre**.
4. Escribe el **Capital inicial**, un número entero de 100 a 1.000.000.000.
5. Ajusta **Comisión (puntos base)** y **Deslizamiento (puntos base)** si quieres.
6. Pulsa **Crear cuenta**.

Debe verse: la cuenta en la tabla con su **Capital inicial**, su **Saldo** y **Sin mesa**.

## Asignar una cuenta a una mesa

1. En la fila de la cuenta, pulsa **Asignar a mesa**.
2. Elige la **Mesa**.
3. Pulsa **Asignar**.

Otra forma: en la tarjeta de la mesa, pulsa **Asignar cuenta**.

Debe verse: la cuenta y su saldo en la tarjeta de la mesa, y el nombre de la mesa en la tabla. Una cuenta solo puede estar en una mesa. Si no hay cuentas libres, crea una antes.

## Quitar una cuenta de una mesa

1. En la fila de la cuenta, pulsa **Quitar de la mesa**.
2. Confirma con **Quitar de la mesa**.

Debe verse: **Sin mesa** en esa cuenta. La cuenta y su saldo se conservan y quedan libres para otra mesa.

## Reiniciar una cuenta

1. En la fila de la cuenta, pulsa **Reiniciar**.
2. Confirma con **Reiniciar cuenta**.

Debe verse: el saldo igual al capital inicial. Se borra el resultado de esa cuenta. Las demás cuentas no cambian.

## Capital del Fondo

El **Capital** del Fondo es la suma de las cuentas asignadas a mesas. Una cuenta sin mesa no cuenta. Separa el capital por estrategia: una mesa mala no se come el capital de otra.

## Si algo falla

- **"No hay ningún bróker conectado".** Reinicia Hokma para recuperar el bróker de Hokma.
- **"No hay cuentas libres".** Crea una cuenta nueva en **Bróker**.
- **"Todas las mesas ya tienen cuenta".** Crea una mesa o quita una cuenta de otra.
- **Conectar Schwab.** Conéctalo en Conexiones: sus cuentas aparecen en esta pestaña con el número enmascarado y sin **Reiniciar**, y las asignas a tus mesas de la misma forma. Su tarjeta tiene el interruptor **Los agentes pueden operar en esta cuenta**, apagado hasta que lo enciendas. Con él encendido, los agentes de la mesa envían órdenes con dinero real a tu cuenta de Schwab y puedes perder dinero.
- **Conectar Interactive Brokers (IBKR).** Conéctalo en Conexiones con IB Gateway abierto en este computador: sus cuentas aparecen en esta pestaña con el número enmascarado y sin **Reiniciar**, y las asignas a tus mesas de la misma forma. Su tarjeta tiene el interruptor **Los agentes pueden operar en esta cuenta**, apagado hasta que lo enciendas. Con él encendido, los agentes de la mesa envían órdenes con dinero real a tu cuenta de IBKR y puedes perder dinero. Si el chat dice que no ve IBKR, revisa que IB Gateway esté abierto y que la tarjeta en Conexiones diga conectado.
