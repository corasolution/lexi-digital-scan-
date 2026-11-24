<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel;

use Illuminate\Database\Eloquent\Model;

/** Staging catalogue row written by TableCatalogMapper. */
class ScanRecord extends Model
{
    protected $table = 'scan_import_records';
    protected $guarded = [];
    protected $casts = ['dublin_core' => 'array', 'local' => 'array', 'digitization' => 'array', 'files' => 'array'];
}
