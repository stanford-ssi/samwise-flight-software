/**
 * @author Ethan Glenn
 * @date 2026-11-20
 *
 * Base class for all tasks in the system
 * Tasks are responsible for performing specific functions in the system (e.g. ADCS, beacon, etc.)
 * This abstract class defines the interface for all tasks
 * 
 * the init() function is called once at the start of the task's lifetime 
 * the dispatch() function is called periodically by the scheduler and is used to perform the task's main function and set the color of the LED associated with the task
 * the do_dispatch() function must be implemented by derived classes, and is called by dispatch() to perform the task's main function
 * the task class keeps track of the task's name, dispatch period, and next dispatch time
 */
#pragma once

#include "slate.h"
#include <expected>
#include "neopixel.h"

class Task{
    public:
    Task(const char *name, uint32_t dispatch_period_ms, uint8_t r, uint8_t g, uint8_t b) : name(name), dispatch_period_ms(dispatch_period_ms), _color{r, g, b} {}
    
    [[nodiscard]] virtual std::expected<void, DriverError> init(Slate &slate) { return {}; }
    [[nodiscard]] std::expected<void, DriverError> dispatch(Slate &slate)
    {
        neopixel_set_color_rgb(_color._r, _color._g, _color._b);
        return do_dispatch(slate);
    }

    const char *name;
    const uint32_t dispatch_period_ms;
    absolute_time_t next_dispatch = 0;

    private:
    struct TaskColor {
        uint8_t _r;
        uint8_t _g;
        uint8_t _b;
    } _color;
    virtual std::expected<void, DriverError> do_dispatch(Slate &slate) = 0;
};