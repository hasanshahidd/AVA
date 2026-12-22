<?php

use Illuminate\Support\Facades\Route;
use Illuminate\Support\Facades\Http;

Route::get('/rates', [RateController::class, 'index']);

Route::middleware(['auth:sanctum'])
    ->prefix('v1')
    ->group(function () {
        Route::apiResource('mandates', MandateController::class);
        Route::post('/mandates/{id}/approve', [MandateController::class, 'approve']);
    });

$r = Http::withoutVerifying()->get('https://sms.example-sms.com/send');
