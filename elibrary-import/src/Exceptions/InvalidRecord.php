<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Exceptions;

/** One item's metadata.json is invalid. That item fails; the rest of the batch continues. */
final class InvalidRecord extends \RuntimeException {}
