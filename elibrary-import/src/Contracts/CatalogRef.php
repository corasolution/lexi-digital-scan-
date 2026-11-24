<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Contracts;

final class CatalogRef
{
    public function __construct(
        public readonly string $id,
        public readonly ?string $fingerprint, // ItemRecord::fingerprint() of the last import, if stored
    ) {}
}
