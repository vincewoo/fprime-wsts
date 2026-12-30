/*
 * zephyr/devicetree.h: the Zephyr API shim of fprime-wsts (docs/zephyr.md). Names of device tree
 * nodes. There is no device tree here: a node is the text it is named by, which no build checks
 * against a board.
 */
#ifndef WSTS_ZEPHYR_DEVICETREE_H
#define WSTS_ZEPHYR_DEVICETREE_H

#define DT_NODELABEL(label) #label
#define DT_ALIAS(alias) #alias
#define DT_CHOSEN(prop) #prop
#define DT_PATH(...) #__VA_ARGS__

#endif
