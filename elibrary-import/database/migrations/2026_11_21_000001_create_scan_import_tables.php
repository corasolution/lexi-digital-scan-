<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration {
    public function up(): void
    {
        Schema::create('scan_import_batches', function (Blueprint $t) {
            $t->id();
            $t->string('batch_id')->index();          // LDS-EXP-<timestamp>
            $t->string('source_path');
            $t->string('status', 20)->default('queued'); // queued|running|done|failed
            $t->boolean('dry_run')->default(false);
            $t->json('counts')->nullable();
            $t->json('report')->nullable();
            $t->text('error')->nullable();
            $t->foreignId('user_id')->nullable()->index();
            $t->timestamp('started_at')->nullable();
            $t->timestamp('finished_at')->nullable();
            $t->timestamps();
        });

        // Staging catalogue used by the default TableCatalogMapper.
        Schema::create('scan_import_records', function (Blueprint $t) {
            $t->id();
            $t->string('accession')->unique();       // dc:identifier from the scanner
            $t->string('item_type', 20);
            $t->text('title');
            $t->json('dublin_core');
            $t->json('local')->nullable();
            $t->json('digitization')->nullable();
            $t->json('files');                        // href => locator
            $t->longText('full_text')->nullable();
            $t->longText('marcxml')->nullable();     // MARC21 record (hand-off to Koha / Alma)
            $t->longText('bibframe')->nullable();    // BIBFRAME 2.0 RDF/XML
            $t->string('fingerprint', 64);
            $t->timestamps();
        });

        // Which files are already stored, with which checksum (object storage can't hash cheaply).
        Schema::create('scan_import_files', function (Blueprint $t) {
            $t->id();
            $t->string('disk', 40);
            $t->string('path', 512);
            $t->char('sha256', 64);
            $t->unsignedBigInteger('bytes')->default(0);
            $t->timestamps();
            $t->unique(['disk', 'path']);
        });
    }

    public function down(): void
    {
        Schema::dropIfExists('scan_import_files');
        Schema::dropIfExists('scan_import_records');
        Schema::dropIfExists('scan_import_batches');
    }
};
