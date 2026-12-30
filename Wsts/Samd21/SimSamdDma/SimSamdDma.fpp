module Wsts {

  @ In place of Samd21.DmaDriver of fprime-samd: does nothing. The drivers that would use the DMA
  @ controller are replaced, and move their bytes themselves.
  passive component SimSamdDma {

  }

}
