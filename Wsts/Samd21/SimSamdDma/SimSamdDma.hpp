// ======================================================================
// \title  SimSamdDma.hpp
// \brief  In place of the DMA driver of fprime-samd: does nothing
// ======================================================================
#ifndef WSTS_SIM_SAMD_DMA_HPP
#define WSTS_SIM_SAMD_DMA_HPP

#include <Wsts/Samd21/SimSamdDma/SimSamdDmaComponentAc.hpp>

namespace Wsts {

class SimSamdDma final : public SimSamdDmaComponentBase {
  public:
    explicit SimSamdDma(const char* compName) : SimSamdDmaComponentBase(compName) {}
    ~SimSamdDma() = default;

    void configure() {}
};

}  // namespace Wsts

#endif
