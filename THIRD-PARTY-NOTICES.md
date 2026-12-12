# Third-party notices

De-ID's own source is released under the MIT License (`LICENSE`). The packaged
Windows build (`De-ID.exe` and its folder) also contains the third-party
components below, each under its own license. The full license texts ship
with each component (in the Python packages' `*.dist-info` folders inside
`_internal/`, and in the bundled data folders); the upstream projects are
linked for reference.

## Copyleft components

| Component | License | Notes |
|---|---|---|
| [PyInstaller](https://pyinstaller.org/) bootloader | GPL-2.0-or-later **with the PyInstaller bootloader exception** | The exception allows distributing the bundled app under its own terms. |
| [pylibjpeg-libjpeg](https://github.com/pydicom/pylibjpeg-libjpeg) (wraps Thomas Richter's libjpeg) | GPL-3.0 | JPEG / JPEG-LS / JPEG XT decoding of compressed DICOM pixel data. Source: the link above. Redistributing the built app must honor the GPL-3.0 terms for this component. |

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
| [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) (only when a build bundles it, in `_internal/assets/tesseract/`) | Apache-2.0 |

## Data

| Item | Source |
|---|---|
| Known-region pixel library, `deid/engine/recipes/DicomPixelAnonymizer.script` | The **MIRC CTP "Burned-in Annotation Library"** from RSNA ([mircwiki.rsna.org](http://mircwiki.rsna.org/index.php?title=The_CTP_DICOM_Pixel_Anonymizer)). Redistributed with its original attribution header; not covered by De-ID's MIT license. |

This list follows `requirements.txt` and `De-ID.spec`. Update it when a
bundled dependency is added, removed or changes license.
