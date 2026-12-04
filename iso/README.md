# ISO storage

The builder keeps one verified installation ISO here, together with its SHA-256 file. A successful build replaces the previous ISO. The original source image is temporary.

The test runner can install the ISO onto a new virtual disk on demand. It retires the previous test disk after a successful boot check. [Build and VM commands](../README.md)
