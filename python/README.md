# fprime-wsts

A Workstation Test Set (WSTS) toolkit for [F´](https://fprime.jpl.nasa.gov/): it runs flight
software on a Linux workstation against simulated hardware. It reads an existing F´ deployment and
writes a new one that builds and runs natively, with the components that touch hardware replaced by
simulation surrogates.

This package has the `fprime-wsts` command, a Python client and pytest plugin, and the C++ library
that simulated deployments are built with.

```bash
fprime-wsts init https://github.com/my-org/my-mission.git --ref v1.2.0
```

See the [user guide](https://vincewoo.github.io/fprime-wsts/) and the
[repository](https://github.com/vincewoo/fprime-wsts).
