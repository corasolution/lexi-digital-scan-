<?php

declare(strict_types=1);

namespace Lexicore\ScanImport\Laravel;

use Illuminate\Support\Facades\Route;
use Illuminate\Support\ServiceProvider;
use Lexicore\ScanImport\Contracts\CatalogMapper;
use Lexicore\ScanImport\Contracts\FileStore;
use Lexicore\ScanImport\Import\Importer;
use Lexicore\ScanImport\Laravel\Console\ImportCommand;
use Lexicore\ScanImport\Laravel\Http\ScanImportController;

final class ScanImportServiceProvider extends ServiceProvider
{
    public function register(): void
    {
        $this->mergeConfigFrom(__DIR__ . '/../../config/scan-import.php', 'scan-import');
        $this->app->bind(FileStore::class, fn () => new DiskFileStore((string) config('scan-import.disk')));
        $this->app->bind(CatalogMapper::class, fn ($app) => $app->make((string) config('scan-import.mapper')));
        $this->app->bind(Importer::class, fn ($app) => new Importer(
            $app->make(FileStore::class), $app->make(CatalogMapper::class), (string) config('scan-import.prefix')));
    }

    public function boot(): void
    {
        $this->loadMigrationsFrom(__DIR__ . '/../../database/migrations');
        $this->publishes([__DIR__ . '/../../config/scan-import.php' => config_path('scan-import.php')], 'scan-import-config');
        if ($this->app->runningInConsole()) {
            $this->commands([ImportCommand::class]);
        }
        if (config('scan-import.http.enabled')) {
            Route::prefix((string) config('scan-import.http.prefix'))
                ->middleware((array) config('scan-import.http.middleware'))
                ->group(function () {
                    Route::post('scan-import', [ScanImportController::class, 'store'])->name('scan-import.store');
                    Route::get('scan-import/{batch}', [ScanImportController::class, 'show'])->whereNumber('batch')->name('scan-import.show');
                    Route::get('scan-import/authors', [ScanImportController::class, 'authors'])->name('scan-import.authors');
                });
        }
    }
}
