module Wsts {

  @ Simulation surrogate for a component that reboots a board into its boot loader when a
  @ host opens its USB port at a certain speed (Zephyr.ZephyrTouchReset). A simulated
  @ computer has neither, so this does nothing.
  passive component SimTouchReset {

  }

}
