using MediatR;
using ShopService.Application.DTOs;
using ShopService.Application.Queries;
using ShopService.Application.Interfaces;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace ShopService.Application.Handlers
{
    public class GetShopsByOwnerIdQueryHandler : IRequestHandler<GetShopsByOwnerIdQuery, IEnumerable<ShopDto>>
    {
        private readonly IShopRepository _shopRepository;

        private readonly IAccountServiceClient _accounts;

        public GetShopsByOwnerIdQueryHandler(IShopRepository shopRepository, IAccountServiceClient accounts)
        {
            _accounts = accounts;
            _shopRepository = shopRepository;
        }

        public async Task<IEnumerable<ShopDto>> Handle(GetShopsByOwnerIdQuery request, CancellationToken cancellationToken)
        {
            var account = await _accounts.GetAccountByAccountIdAsync(request.AccountId);
            var shop = Guid.TryParse(account?.ShopId, out var shopId)
                ? await _shopRepository.GetByIdAsync(shopId.ToString())
                : null;
            var shops = shop == null || shop.IsDeleted ? [] : new[] { shop };

            return shops.Select(shop => new ShopDto
            {
                Id = shop.Id,
                ShopName = shop.ShopName,
                Description = shop.Description,
                LogoURL = shop.LogoURL,
                CoverImageURL = shop.CoverImageURL,
                RatingAverage = shop.RatingAverage,
                TotalReview = shop.TotalReview,
                RegistrationDate = shop.RegistrationDate,
                ApprovalStatus = shop.ApprovalStatus.ToString(),
                ApprovalDate = shop.ApprovalDate,
                BankAccountNumber = shop.BankAccountNumber,
                BankName = shop.BankName,
                TaxNumber = shop.TaxNumber,
                TotalProduct = shop.TotalProduct,
                CompleteRate = shop.CompleteRate,
                Status = shop.Status == ShopService.Domain.Enums.ShopStatus.Active,
                CreatedAt = shop.CreatedAt,
                CreatedBy = shop.CreatedBy,
                LastModifiedAt = shop.LastModifiedAt,
                LastModifiedBy = shop.LastModifiedBy,
                AccountId = request.AccountId 
            }).ToList();
        }
    }
}