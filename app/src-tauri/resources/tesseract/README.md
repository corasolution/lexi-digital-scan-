Staged by `scripts/fetch-tesseract.ps1` (Windows) / `scripts/fetch-tesseract.sh` (macOS):

    bin/tesseract(.exe) + its DLLs / dylibs (relocatable)
    tessdata/khm.traineddata, eng.traineddata, osd.traineddata, configs/, pdf.ttf

Bundled into the installer as resources/tesseract/. On first run the engine copies tessdata into
the user-writable app-data folder (LEXI_TESSDATA); Settings → OCR models installs better variants.
Linux .deb builds don't bundle it: they depend on tesseract-ocr + tesseract-ocr-khm instead.
