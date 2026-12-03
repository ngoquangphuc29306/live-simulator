using ShopService.Domain.Enums;

namespace ShopService.Application.DTOs
{
    public class ShopAccountDTO
    {
        public Guid Id { get; set; }
        public string Fullname { get; set; } = string.Empty;
        public RoleType Role { get; set; }
    }

    public enum RoleType
    {
        Admin = 0,
        Customer = 1,
        Seller = 2,
        Moderator = 3,
        Guest = 4,
        OperationManager = 5,
        ITAdmin = 6
    }
}