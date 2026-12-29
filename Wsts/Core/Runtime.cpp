// ======================================================================
// \title  Runtime.cpp
// \brief  Start-up of the WSTS runtime inside a simulated deployment
// ======================================================================
#include <Wsts/Core/Runtime.hpp>

#include <atomic>
#include <thread>
#include <chrono>
#include <cstdio>
#include <cstdlib>

#include <Wsts/Core/Activity.hpp>
#include <Wsts/Core/Boot.hpp>
#include <Wsts/Core/Bridge.hpp>
#include <Wsts/Core/Control.hpp>
#include <Wsts/Core/LastCall.hpp>
#include <Wsts/Core/Power.hpp>
#include <Wsts/Core/Storage.hpp>

namespace Wsts {

namespace {

std::atomic<bool> s_started{false};

std::string env(const char* name, const std::string& fallback) {
    const char* value = std::getenv(name);
    return (value != nullptr) ? std::string(value) : fallback;
}

void run(const JsonObj& action) {
    std::string error;
    if (!Control::get().exec(action, error)) {
        std::fprintf(stderr, "[WSTS] %s failed: %s\n", action.str("op").c_str(), error.c_str());
    }
}

}  // namespace

void Runtime::start(const RuntimeConfig& config) {
    if (s_started.exchange(true)) {
        return;
    }
    Control& control = Control::get();
    Boot& boot = Boot::get();
    const std::string bootFile = env("WSTS_BOOT_FILE", "");
    if (!bootFile.empty()) {
        // Someone starts this deployment again when it reboots (Boot.hpp)
        (void)boot.open(bootFile, std::strtoull(env("WSTS_BOOT", "1").c_str(), nullptr, 10),
                        env("WSTS_BOOT_CAUSE", ""));
    }
    const bool again = boot.number() > 1;
    const std::string epoch = env("WSTS_EPOCH", "");
    if (!epoch.empty() && std::atoll(epoch.c_str()) > 0) {
        control.setEpoch(static_cast<std::uint64_t>(std::atoll(epoch.c_str())));
    } else if (config.epoch != 0) {
        control.setEpoch(config.epoch);
    }
    if (again) {
        // A later boot joins the run where that has got to, driven as it was
        control.resumeRun(std::strtoull(env("WSTS_START_TICK", "0").c_str(), nullptr, 10),
                          env("WSTS_BOOT_CLOCK", "") == "epoch");
    } else {
        const std::string stepped = env("WSTS_STEPPED", "");
        control.setStepped(stepped.empty() ? config.stepped : stepped == "1");
        if (env("WSTS_LOCKSTEP", "") == "1") {
            // An element of a system that is stepped as a whole: its ticks are the conductor's
            control.setLockstep(true);
        }
    }
    Power::get().start();
    if (control.stepped()) {
        // From here to the first tick the deployment's start-up code runs by itself: what
        // it sends waits on the queues, and the tasks begin on it together, in their
        // order. Start-up that waits for a task to answer would wait for ever: after a
        // while the tasks are let go, and the log says so.
        Activity::get().holdTasks(true);
        std::thread([]() {
            std::this_thread::sleep_for(std::chrono::seconds(5));
            if (Activity::get().holdingTasks()) {
                std::fprintf(stderr, "[WSTS] stepped time: no tick was asked for within 5 s of start-up; the tasks "
                                     "run now, and the order of what they do before the first tick is not fixed\n");
                Activity::get().holdTasks(false);
            }
        }).detach();
    }
    const std::string limit = env("WSTS_STEP_LIMIT_MS", "");
    if (!limit.empty() && std::atol(limit.c_str()) > 0) {
        control.setStepLimit(static_cast<std::uint32_t>(std::atol(limit.c_str())));
    }
    const std::string hungTask = env("WSTS_HUNG_TASK", config.hungTask);
    Control::HungTask what = Control::HungTask::WATCHDOG;
    if (Control::parseHungTask(hungTask, what)) {
        control.setHungTask(what);
    } else {
        std::fprintf(stderr, "[WSTS] WSTS_HUNG_TASK is '%s', and has to be watchdog, stop or go_on: watchdog it is\n",
                     hungTask.c_str());
    }
    if (env("WSTS_START_PAUSED", "") == "1") {
        // Whoever asked (the launcher, for models that attach through the bridge) resumes
        JsonObj action;
        action.set("op", "pause");
        run(action);
    }
    if (again && env("WSTS_BOOT_HOLD", "") == "1") {
        control.hold();  // until the bridge's `go`
    }
    (void)Bridge::get().start(env("WSTS_BRIDGE", config.bridge));

    const std::string record = env("WSTS_RECORD", "");
    if (!record.empty()) {
        JsonObj action;
        action.set("op", "record_start").set("path", record);
        if (again) {
            action.setNum("from", 0);  // its ticks count on from the first boot's
        }
        run(action);
    }
    if (again) {
        control.booted();
        control.resumeWorld();
    } else {
        Storage::get().rollBack();  // an earlier run's is not this one's
    }
    control.bootModels();
    if (boot.supervised()) {
        LastCall::install([]() { Control::get().saveDevices(); });
    }
    const std::string scenario = env("WSTS_SCENARIO", "");
    if (!scenario.empty() && !again) {  // a later boot goes on with the one that was playing
        JsonObj load;
        load.set("op", "scenario_load").set("path", scenario).set("mode", env("WSTS_SCENARIO_MODE", "stimulus"));
        run(load);
        JsonObj start;
        start.set("op", "scenario_start");
        run(start);
    }
    if (!control.hasTickSource()) {
        control.startInternalTicker(config.internalTickHz);
    }
}

void Runtime::stop() {
    if (!s_started.exchange(false)) {
        return;
    }
    Control::get().stopInternalTicker();
    Control::get().stopClocks();
    JsonObj action;
    action.set("op", "record_stop");
    std::string error;
    (void)Control::get().exec(action, error);
    Bridge::get().stop();
    Control::get().saveDevices();  // flight software that ends itself in good order may be started again
}

}  // namespace Wsts
