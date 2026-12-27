<?php

/**
 * Тема «lessons»: захист спільних логінів груп.
 *
 * Спільний логін має external_auth_id виду "shared:<кімната>". Без цього захисту будь-хто з групи
 * міг би змінити пароль, увімкнути MFA або видалити обліковий запис і відрізати доступ усім іншим.
 */

use BookStack\Facades\Theme;
use BookStack\Theming\ThemeEvents;
use Illuminate\Http\Request;

Theme::listen(ThemeEvents::WEB_MIDDLEWARE_BEFORE, function (Request $request) {
    if (!$request->is('my-account', 'my-account/*', 'mfa', 'mfa/*')) {
        return null;
    }

    $user = auth()->user();
    if (!$user || !str_starts_with((string) $user->external_auth_id, 'shared:')) {
        return null;
    }

    session()->flash('error', 'Це спільний логін групи: його налаштування змінює лише адміністратор.');

    return redirect('/');
});
