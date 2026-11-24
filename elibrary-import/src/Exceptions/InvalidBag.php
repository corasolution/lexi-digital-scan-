<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Exceptions;

/** The package as a whole is unusable (tampered, truncated, wrong format). Nothing is imported. */
final class InvalidBag extends \RuntimeException {}
