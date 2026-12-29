module Cdh {

  @ A pin of the board's GPIO controller: F Prime's GPIO driver interface over the VxWorks
  @ GPIO library. fprime-vxworks has no GPIO driver.
  passive component BoardGpio {

    import Drv.Gpio

  }

}
