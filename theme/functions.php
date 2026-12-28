<?php

/**
 * Тема «lessons»: вхід за посиланням групи та захист спільних логінів.
 *
 * Спільний логін має external_auth_id виду "shared:<кімната>".
 *  - https://<сайт>/g/<ключ> входить у спільний логін без пароля. У базі лежить лише SHA-256 ключа.
 *  - Ключ запам'ятовується на пристрої (зашифрований cookie), тому учень входить один раз.
 *    Стандартне «Запам'ятати мене» тут не годиться: воно одне на логін і скидається в усіх,
 *    щойно хтось із групи вийде або введе пароль.
 *  - Після зміни посилання або пароля відкриті сеанси завершуються.
 *  - Змінити пароль чи пошту, увімкнути MFA або видалити спільний логін з нього самого не можна.
 */

use BookStack\Access\LoginService;
use BookStack\Facades\Theme;
use BookStack\Settings\Setting;
use BookStack\Theming\ThemeEvents;
use BookStack\Users\Models\User;
use Illuminate\Http\Request;
use Illuminate\Routing\Router;
use Illuminate\Support\Facades\Cookie;

const LESSONS_COOKIE = 'lessons_key';
const LESSONS_COOKIE_MINUTES = 60 * 24 * 365;

function lessonsIsShared(?User $user): bool
{
    return $user !== null && str_starts_with((string) $user->external_auth_id, 'shared:');
}

function lessonsUserByKey(mixed $key): ?User
{
    if (!is_string($key) || strlen($key) < 24) {
        return null;
    }
    // toBase(): модель Setting перетворила б рядковий ключ на число
    $name = Setting::query()->toBase()
        ->where('setting_key', 'like', 'user:%:lessons-link')
        ->where('value', '=', hash('sha256', $key))
        ->value('setting_key');
    $user = $name ? User::query()->find((int) explode(':', $name)[1]) : null;

    return lessonsIsShared($user) ? $user : null;
}

/** Змінюється разом із паролем або посиланням групи. */
function lessonsEpoch(User $user): string
{
    return hash('sha256', $user->password . setting()->getUser($user, 'lessons-link', ''));
}

function lessonsLogin(User $user, string $key): void
{
    app(LoginService::class)->login($user, 'lessons-link');
    session()->put('lessons-epoch', lessonsEpoch($user));
    Cookie::queue(LESSONS_COOKIE, $key, LESSONS_COOKIE_MINUTES);
}

/** Вихід лише на цьому пристрої: auth()->logout() зачепив би решту групи. */
function lessonsLogoutDevice(): void
{
    auth()->logoutCurrentDevice();
    session()->invalidate();
    session()->regenerateToken();
}

Theme::listen(ThemeEvents::ROUTES_REGISTER_WEB, function (Router $router) {
    $router->get('/g/{key}', function (string $key) {
        $user = lessonsUserByKey($key);
        if (!$user) {
            session()->flash('error', 'Посилання недійсне або його замінили. Попросіть нове у ведучого групи.');

            return redirect('/login');
        }

        $current = auth()->user();
        if ($current && !lessonsIsShared($current)) {
            session()->flash('warning', "Ви вже увійшли як {$current->name}, тому посилання групи не застосовано.");

            return redirect('/');
        }
        if ($current && $current->id !== $user->id) {
            lessonsLogoutDevice();
        }
        lessonsLogin($user, $key);

        return redirect('/');
    });
});

Theme::listen(ThemeEvents::WEB_MIDDLEWARE_BEFORE, function (Request $request) {
    if ($request->is('g/*')) {
        return null;
    }

    $user = auth()->user();
    if (lessonsIsShared($user)) {
        $epoch = lessonsEpoch($user);
        if (session()->get('lessons-epoch', $epoch) !== $epoch) {
            lessonsLogoutDevice();
            $user = null;
        } else {
            session()->put('lessons-epoch', $epoch);
        }
    }

    if ($user === null) {
        $key = $request->cookie(LESSONS_COOKIE);
        $byKey = lessonsUserByKey($key);
        // На сторінці входу не втручаємось: там може входити ведучий
        if (!$byKey || !$request->isMethod('GET') || $request->is('login')) {
            return null;
        }
        lessonsLogin($byKey, $key);
        $user = $byKey;
    }

    if (!lessonsIsShared($user)) {
        return null;
    }

    if ($request->is('logout')) {
        lessonsLogoutDevice();

        return redirect('/login')->withCookie(Cookie::forget(LESSONS_COOKIE));
    }

    if ($request->is('my-account', 'my-account/*', 'mfa', 'mfa/*')) {
        session()->flash('error', 'Це спільний логін групи: його налаштування змінює лише адміністратор.');

        return redirect('/');
    }

    return null;
});
