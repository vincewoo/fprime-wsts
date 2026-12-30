// What a class can hold that topology code sees, read by `scaffold` and compiled nowhere
#include <vendor_hal.h>
#include "Fw/Types/SuccessEnumAc.hpp"
#include "Shapes/SpiMasterComponentAc.hpp"
namespace Shapes {
class SpiMaster final : public SpiMasterComponentBase {
    friend class SpiMasterTester;

  public:
    //! The modes: { not a block }
    enum Mode { MODE_0, MODE_1 = 1 };
    struct Timing {
        U32 setup_ns = 0;  // before the clock
        U32 hold_ns = 0;
    };
    static constexpr U32 MAX_HZ = 12000000;
    using Pin = U8;

    explicit SpiMaster(const char* name) : SpiMasterComponentBase(name), m_hal(nullptr) {}
    ~SpiMaster() override = default;
    SpiMaster(const SpiMaster&) = delete;
    SpiMaster& operator=(const SpiMaster&) = delete;

    void configure(hal_spi_t* hal, U32 hz = MAX_HZ, Mode mode = MODE_0, const Timing& timing = {});
    void attach(hal_dma_t* dma = nullptr);
    Fw::Success start() { return Fw::Success::SUCCESS; }
    bool isBusy() const { return m_busy; }
    const Timing* timing() const;
    static void onInterrupt(U32 number) {
        if (number != 0) {
            s_seen = true;
        }
    }
    hal_spi_t& hal();

  private:
    bool transfer_handler(FwIndexType portNum, U8 chip, Fw::Buffer& tx, Fw::Buffer& rx) override;
    hal_spi_t* m_hal;
    bool m_busy = false;
    static bool s_seen;
};
}  // namespace Shapes
