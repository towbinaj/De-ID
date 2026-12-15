# Third-party notices

De-ID's own source is released under the MIT License (`LICENSE`). The packaged
Windows build (`De-ID.exe` and its folder) also contains the third-party
components below, each under its own license. The full license texts ship
with each component (in the Python packages' `*.dist-info` folders inside
`_internal/`, and in the bundled data folders); the upstream projects are
linked for reference. The libraries that come with the bundled Tesseract OCR
engine are unmodified MSYS2 builds; their license texts and sources are at the
upstream links and in the MSYS2 source packages of the same names
(<https://packages.msys2.org/>).

## Copyleft components

| Component | License | Notes |
|---|---|---|
| [PyInstaller](https://pyinstaller.org/) bootloader | GPL-2.0-or-later **with the PyInstaller bootloader exception** | The exception allows distributing the bundled app under its own terms. |
| [pylibjpeg-libjpeg](https://github.com/pydicom/pylibjpeg-libjpeg) (wraps Thomas Richter's libjpeg) | GPL-3.0 | JPEG / JPEG-LS / JPEG XT decoding of compressed DICOM pixel data. Source: the link above. Redistributing the built app must honor the GPL-3.0 terms for this component. |
| [JBIG-KIT](https://www.cl.cam.ac.uk/~mgk25/jbigkit/) 2.1 (`libjbig-0.dll`, part of the bundled Tesseract) | GPL-2.0-or-later | Loaded by libtiff inside the separate `tesseract.exe` process. Unmodified MSYS2 build; source: the link above, or the MSYS2 `mingw-w64-x86_64-jbigkit` source package. |
| [GNU libiconv](https://www.gnu.org/software/libiconv/) (`libiconv-2.dll`, part of the bundled Tesseract) | LGPL-2.1-or-later | Unmodified shared library; it can be replaced with another build. Source: the link above, or the MSYS2 `mingw-w64-x86_64-libiconv` source package. |

## Permissive components

| Component | License |
|---|---|
| [Python](https://www.python.org/) runtime and standard library | PSF License |
| [Tcl/Tk](https://www.tcl-lang.org/) | Tcl/Tk license (BSD-style) |
| [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) | MIT |
| [darkdetect](https://github.com/albertosottile/darkdetect) | BSD-3-Clause |
| [dicom-anonymizer](https://github.com/KitwareMedical/dicom-anonymizer) | BSD-3-Clause |
| [et_xmlfile](https://foss.heptapod.net/openpyxl/et_xmlfile) | MIT |
| [NumPy](https://numpy.org/) | BSD-3-Clause (with bundled 0BSD / MIT / Zlib / CC0 parts) |
| [openpyxl](https://foss.heptapod.net/openpyxl/openpyxl) | MIT |
| [packaging](https://github.com/pypa/packaging) | Apache-2.0 or BSD-2-Clause |
| [Pillow](https://python-pillow.org/) | MIT-CMU (HPND) |
| [pydicom](https://github.com/pydicom/pydicom) | MIT |
| [pylibjpeg](https://github.com/pydicom/pylibjpeg) | MIT |
| [pylibjpeg-openjpeg](https://github.com/pydicom/pylibjpeg-openjpeg) (wraps [OpenJPEG](https://www.openjpeg.org/), BSD-2-Clause) | MIT |
| [pynetdicom](https://github.com/pydicom/pynetdicom) | MIT |
| [tkinterdnd2](https://github.com/Eliav2/tkinterdnd2) (wraps tkdnd, BSD-style) | MIT |
| [pywin32](https://github.com/mhammond/pywin32) | PSF License |
| [OHIF Viewer](https://ohif.org/) (`@ohif/app`, in `_internal/assets/ohif-viewer/`) | MIT |
| [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) 5.4.0 (official Windows build by [UB Mannheim](https://github.com/UB-Mannheim/tesseract), in `_internal/assets/tesseract/`; license in its `doc/`) | Apache-2.0 |
| [Leptonica](http://www.leptonica.org/) (Tesseract's image library) | BSD-2-Clause |
| [libtiff](https://libtiff.gitlab.io/libtiff/) 4.6 | libtiff license (BSD-style) |
| [libpng](http://www.libpng.org/) | libpng license |
| [libjpeg-turbo](https://libjpeg-turbo.org/) | IJG + BSD-3-Clause + Zlib |
| [libwebp / libsharpyuv / libwebpmux](https://chromium.googlesource.com/webm/libwebp) | BSD-3-Clause |
| [GIFLIB](https://giflib.sourceforge.net/) | MIT |
| [OpenJPEG](https://www.openjpeg.org/) (`libopenjp2`) | BSD-2-Clause |
| [LERC](https://github.com/Esri/lerc) | Apache-2.0 |
| [libarchive](https://www.libarchive.org/) | BSD-2-Clause |
| [OpenSSL](https://www.openssl.org/) 3.3 (`libcrypto`) | Apache-2.0 |
| [zlib](https://zlib.net/), [libdeflate](https://github.com/ebiggers/libdeflate) (MIT), [bzip2](https://sourceware.org/bzip2/) (bzip2 license), [xz / liblzma](https://tukaani.org/xz/) (0BSD), [LZ4](https://github.com/lz4/lz4) (BSD-2-Clause), [Zstandard](https://github.com/facebook/zstd) (BSD-3-Clause), [BLAKE2 / libb2](https://github.com/BLAKE2/libb2) (CC0-1.0), [Expat](https://libexpat.github.io/) (MIT) | as listed; zlib: Zlib |
| MinGW-w64 runtime: `libgcc_s_seh-1`, `libstdc++-6` (GCC runtime) and `libwinpthread-1` | GPL-3.0 with the **GCC Runtime Library Exception** (allows distribution under any terms); winpthreads: MIT / BSD-3-Clause |

## Data

| Item | Source |
|---|---|
| Known-region pixel library, `deid/engine/recipes/DicomPixelAnonymizer.script` | The **MIRC CTP "Burned-in Annotation Library"** from RSNA ([mircwiki.rsna.org](http://mircwiki.rsna.org/index.php?title=The_CTP_DICOM_Pixel_Anonymizer)). Redistributed with its original attribution header; not covered by De-ID's MIT license. |

This list follows `requirements.txt` and `De-ID.spec`. Update it when a
bundled dependency is added, removed or changes license.
