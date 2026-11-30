using AccountService.Application.Commands;
using AccountService.Application.Interfaces;

namespace AccountService.Application.Services
{
    public static class AccountUpdateAccess
    {
        /// <summary>
        /// False when the caller may not edit this account at all. Otherwise strips the fields the caller
        /// may not change: the web forms send them back unchanged, so they are ignored rather than rejected.
        /// </summary>
        public static async Task<bool> RestrictAsync(
            IAccountManagementService accounts, UpdateAccountCommand command, Guid callerId, bool isItAdmin)
        {
            if (isItAdmin) return true;

            var isSelf = callerId == command.Id;
            // A seller managing their own moderator may also switch them on and off.
            if (!isSelf && !await accounts.CanManageAccountStatusAsync(callerId, command.Id)) return false;

            command.Role = null;
            command.ShopId = null;
            command.IsVerified = null;
            command.CompleteRate = null;
            if (isSelf) command.IsActive = null;
            return true;
        }
    }
}
