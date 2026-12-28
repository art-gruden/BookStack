<?php

/**
 * Те, чого немає в REST API BookStack: токени та початкові налаштування.
 * Запускається від користувача bookstack:
 *   php helper.php <тека BookStack> token admin|<id користувача> <назва> <днів>
 *   php helper.php <тека BookStack> revoke <token_id>
 *   php helper.php <тека BookStack> settings <назва сайту>
 *   php helper.php <тека BookStack> link <id користувача> <sha256 ключа>   (посилання групи)
 *   php helper.php <тека BookStack> forget <id користувача>                 (скинути «Запам'ятати мене»)
 */

use BookStack\Api\ApiToken;
use BookStack\Users\Models\Role;
use BookStack\Users\Models\User;
use Illuminate\Support\Facades\Hash;
use Illuminate\Support\Str;

[$self, $root, $action] = array_pad($argv, 3, '');
require $root . '/vendor/autoload.php';
$app = require $root . '/bootstrap/app.php';
$app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();

switch ($action) {
    case 'token':
        [, , , $who, $name, $days] = $argv;
        $user = $who === 'admin'
            ? Role::getSystemRole('admin')->users()->orderBy('users.id')->firstOrFail()
            : User::query()->findOrFail((int) $who);
        $secret = Str::random(32);
        $token = (new ApiToken())->forceFill([
            'name'       => $name,
            'token_id'   => Str::random(32),
            'secret'     => Hash::make($secret),
            'user_id'    => $user->id,
            'expires_at' => now()->addDays((int) $days)->format('Y-m-d'),
        ]);
        $token->save();
        echo $token->token_id . ':' . $secret . "\n";
        break;

    case 'revoke':
        ApiToken::query()->where('token_id', '=', $argv[3])->delete();
        break;

    case 'link':
        $user = User::query()->findOrFail((int) $argv[3]);
        setting()->putUser($user, 'lessons-link', $argv[4]);
        $user->forceFill(['remember_token' => Str::random(60)])->saveQuietly();
        break;

    case 'forget':
        User::query()->findOrFail((int) $argv[3])->forceFill(['remember_token' => Str::random(60)])->saveQuietly();
        break;

    case 'settings':
        setting()->put('app-name', $argv[3]);
        setting()->put('app-homepage-type', 'books');   // після входу учень одразу бачить книгу своєї групи
        setting()->put('app-public', 'false');
        setting()->put('registration-enabled', 'false');
        break;

    default:
        fwrite(STDERR, "невідома дія: $action\n");
        exit(2);
}
