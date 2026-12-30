module Wsts {

  @ Simulation surrogate for Samd21.AdcDriver of fprime-samd. A conversion reads a register of the WSTS
  @ register endpoint this instance is bound to: at offset 4 times the number of the analog input
  @ (AIN3 is at 0x0C, the temperature sensor TEMP at 0x60).
  passive component SimSamdAdc {

    @ Start a conversion
    sync input port readAdc: [Samd21.ADC_CHANNEL_COUNT] Samd21.AdcRead

    @ Its result, from activeIn
    output port adcResult: [Samd21.ADC_CHANNEL_COUNT] Samd21.AdcResult

    @ Delivers the result. Called by the main loop
    sync input port activeIn: Svc.ActiveSched

  }

}
