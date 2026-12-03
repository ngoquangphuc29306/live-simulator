using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using MediatR;
using Microsoft.Extensions.Logging;
using ShopService.Application.Commands;
using ShopService.Application.DTOs;
using ShopService.Application.Events;
using ShopService.Application.Interfaces;
using ShopService.Application.Queries;
using ShopService.Domain.Entities;
using ShopService.Domain.Enums;
using Shared.Common.Domain.Bases;

namespace ShopService.Application.Services
{
    public class ShopManagementService : IShopManagementService
    {
        private readonly IShopRepository _shopRepository;
        private readonly IAccountServiceClient _accountServiceClient;
        private readonly IMediator _mediator;
        private readonly ILogger<ShopManagementService> _logger;
        private readonly IMessagePublisher _messagePublisher;
        private readonly IProductServiceClient _productServiceClient;
        public ShopManagementService(
            IShopRepository shopRepository,
            IAccountServiceClient accountServiceClient,
            IMediator mediator,
            IProductServiceClient productServiceClient,
            ILogger<ShopManagementService> logger,
            IMessagePublisher messagePublisher)
        {
            _shopRepository = shopRepository;
            _accountServiceClient = accountServiceClient;
            _productServiceClient = productServiceClient;
            _mediator = mediator;
            _logger = logger;
            _messagePublisher = messagePublisher;
        }

        #region CRUD Shop Operations

        public async Task<ShopDto> CreateShopAsync(CreateShopDto createShopDto, Guid createdByAccountId, string accessToken)
        {
            try
            {
                var command = new CreateShopCommand
                {
                    ShopName = createShopDto.ShopName,
                    Description = createShopDto.Description,
                    LogoURL = createShopDto.LogoURL,
                    CoverImageURL = createShopDto.CoverImageURL,
                    BusinessLicenseImageURL = createShopDto.BusinessLicenseImageURL,
                    AccountId = createdByAccountId,
                    CreatedBy = createdByAccountId.ToString(),
                    City = createShopDto.City,
                    Country = createShopDto.Country,
                     District = createShopDto.District,
                     PhoneNumber = createShopDto.PhoneNumber,
                     PostalCode = createShopDto.PostalCode,
                     Street = createShopDto.Street,
                     Ward = createShopDto.Ward,
                     AccessToken = accessToken,
                     Tax = createShopDto.Tax,
                     BankNumber = createShopDto.BankNumber,
                     BankName = createShopDto.BankName  
                };

                var result = await _mediator.Send(command);
                return result;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi tạo shop mới bởi tài khoản {AccountId}", createdByAccountId);
                throw;
            }
        }

        public async Task<ShopDto> UpdateShopAsync(UpdateShopCommand updateShopCommand)
        {
            try
            {
                var result = await _mediator.Send(updateShopCommand);
                return result;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi cập nhật shop {ShopId}", updateShopCommand.Id);
                throw;
            }
        }

        public async Task<bool> DeleteShopAsync(Guid shopId, Guid deletedByAccountId)
        {
            try
            {
                // Kiểm tra shop tồn tại
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null)
                {
                    _logger.LogWarning("Không thể xóa: Shop {ShopId} không tồn tại", shopId);
                    return false;
                }

                // Kiểm tra người thực hiện có quyền xóa shop
                if (!await HasShopPermissionAsync(shopId, deletedByAccountId, "Owner"))
                {
                    _logger.LogWarning("Tài khoản {AccountId} không có quyền xóa shop {ShopId}", deletedByAccountId, shopId);
                    return false;
                }

                // Đánh dấu xóa (soft delete)
                shop.Delete(deletedByAccountId.ToString());
                await _shopRepository.ReplaceAsync(shop.Id.ToString(), shop);

                // Publish event
                await _messagePublisher.PublishAsync(new ShopStatusChanged
                {
                    ShopId = shopId,
                    ShopName = shop.ShopName,
                    Status = "Deleted",
                    AccountId = deletedByAccountId,
                    Timestamp = DateTime.UtcNow
                });

                _logger.LogInformation("Đã xóa shop {ShopId} bởi {AccountId}", shopId, deletedByAccountId);
                return true;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi xóa shop {ShopId}", shopId);
                return false;
            }
        }

        public async Task<ShopDto?> GetShopByIdAsync(Guid shopId)
        {
            try
            {
                var query = new GetShopByIdQuery { Id = shopId };
                var result = await _mediator.Send(query);
                // Nếu có kết quả, cập nhật AccountId
                if (result != null)
                {
                    var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                    if (shop != null)
                    {
                        var enhancedResult = MapShopToDto(shop);
                        return enhancedResult;
                    }
                }
                return result;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi lấy thông tin shop {ShopId}", shopId);
                return null;
            }
        }

        public async Task<IEnumerable<ShopDto>> GetAllShopsAsync()
        {
            try
            {
                var shops = await _shopRepository.GetAllAsync();
                var shopDtos = new List<ShopDto>();

                foreach (var shop in shops)
                {
                    var shopDto = MapShopToDto(shop);
                    shopDtos.Add(shopDto);
                }

                return shopDtos;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi lấy tất cả các shop");
                return Enumerable.Empty<ShopDto>();
            }
        }

        public async Task<ShopDto> UpdateRejectedShopAsync(UpdateRejectedShopDTO createShopDto, Guid createdByAccountId, string accessToken, Guid id)
        {
            try
            {
                var command = new UpdateRejectedShopCommand
                {
                    Id = id,
                    ShopName = createShopDto.ShopName,
                    Description = createShopDto.Description,
                    LogoURL = createShopDto.LogoURL,
                    CoverImageURL = createShopDto.CoverImageURL,
                    CreatedBy = createdByAccountId.ToString(),
                    City = createShopDto.City,
                    Country = createShopDto.Country,
                    District = createShopDto.District,
                    PhoneNumber = createShopDto.PhoneNumber,
                    PostalCode = createShopDto.PostalCode,
                    Street = createShopDto.Street,
                    Ward = createShopDto.Ward,
                    AccessToken = accessToken,
                    Tax = createShopDto.Tax,
                    BankName = createShopDto.BankName,
                    BankNumber = createShopDto.BankNumber
                };

                var result = await _mediator.Send(command);
                return result;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi tạo shop mới bởi tài khoản {AccountId}", createdByAccountId);
                throw;
            }
        }

        public async Task<PagedResult<ShopDto>> GetShopsPagedAsync(
            int pageNumber, 
            int pageSize,
            ShopStatus? status = null,
            ApprovalStatus? approvalStatus = null,
            string? searchTerm = null,
            string? sortBy = null,
            bool ascending = true)
        {
            try
            {
                var pagedShops = await _shopRepository.GetPagedShopsAsync(
                    pageNumber,
                    pageSize,
                    status,
                    approvalStatus,
                    searchTerm,
                    sortBy,
                    ascending);

                var shopDtos = new List<ShopDto>();
                foreach (var shop in pagedShops.Items)
                {
                    var shopDto = MapShopToDto(shop);
                    shopDtos.Add(shopDto);
                }

                return new PagedResult<ShopDto>
                {
                    Items = shopDtos,
                    CurrentPage = pagedShops.CurrentPage,
                    PageSize = pagedShops.PageSize,
                    TotalCount = pagedShops.TotalCount
                };
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi lấy danh sách shop phân trang");
                return new PagedResult<ShopDto>
                {
                    Items = Enumerable.Empty<ShopDto>(),
                    CurrentPage = pageNumber,
                    PageSize = pageSize,
                    TotalCount = 0
                };
            }
        }

        public async Task<IEnumerable<ShopDto>> GetShopsByStatusAsync(ShopStatus status)
        {
            try
            {
                var shops = await _shopRepository.GetByStatusAsync(status);

                var shopDtos = new List<ShopDto>();
                foreach (var shop in shops)
                {
                    var shopDto = MapShopToDto(shop);
                    shopDtos.Add(shopDto);
                }

                return shopDtos;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi lấy danh sách shop theo trạng thái {Status}", status);
                return Enumerable.Empty<ShopDto>();
            }
        }

        public async Task<IEnumerable<ShopDto>> GetShopsByApprovalStatusAsync(ApprovalStatus approvalStatus)
        {
            try
            {
                var query = new GetShopsByApprovalStatusQuery { Status = approvalStatus };
                var result = await _mediator.Send(query);
                // ✅ FIX: Cập nhật AccountId cho kết quả từ Mediator
                var enhancedResults = new List<ShopDto>();
                foreach (var shopDto in result)
                {
                    var shop = await _shopRepository.GetByIdAsync(shopDto.Id.ToString());
                    if (shop != null)
                    {
                        var enhancedShop = MapShopToDto(shop);
                        enhancedResults.Add(enhancedShop);
                    }
                    else
                    {
                        enhancedResults.Add(shopDto);
                    }
                }

                return enhancedResults;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi lấy danh sách shop theo trạng thái phê duyệt {ApprovalStatus}", approvalStatus);
                return Enumerable.Empty<ShopDto>();
            }
        }

        public async Task<IEnumerable<ShopDto>> SearchShopsByNameAsync(string nameQuery)
        {
            try
            {
                var query = new SearchShopsQuery { SearchTerm = nameQuery };
                var result = await _mediator.Send(query);

                // ✅ FIX: Cập nhật AccountId cho kết quả từ Mediator
                var enhancedResults = new List<ShopDto>();
                foreach (var shopDto in result.Items)
                {
                    // Lấy shop entity để có thể map AccountId
                    var shop = await _shopRepository.GetByIdAsync(shopDto.Id.ToString());
                    if (shop != null)
                    {
                        var enhancedShop = MapShopToDto(shop);
                        enhancedResults.Add(enhancedShop);
                    }
                    else
                    {
                        enhancedResults.Add(shopDto); // Fallback nếu không tìm thấy
                    }
                }

                return enhancedResults;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi tìm kiếm shop với từ khóa {NameQuery}", nameQuery);
                return Enumerable.Empty<ShopDto>();
            }
        }

        public async Task<IEnumerable<ShopDto>> GetShopsByAccountIdAsync(Guid accountId)
        {
            try
            {
                var query = new GetShopsByOwnerIdQuery { AccountId = accountId };
                var result = await _mediator.Send(query);
                var enhancedResults = new List<ShopDto>();
                foreach (var shopDto in result)
                {
                    var shop = await _shopRepository.GetByIdAsync(shopDto.Id.ToString());
                    if (shop != null)
                    {
                        var enhancedShop = MapShopToDto(shop);
                        enhancedResults.Add(enhancedShop);
                    }
                    else
                    {
                        enhancedResults.Add(shopDto);
                    }
                }

                return enhancedResults;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi lấy danh sách shop của tài khoản {AccountId}", accountId);
                return Enumerable.Empty<ShopDto>();
            }
        }

        public async Task<ShopDto> UpdateShopBankingInfoAsync(Guid shopId, UpdateBankingInfoDto bankingInfo, Guid updatedByAccountId)
        {
            try
            {
                var command = new UpdateBankingInfoCommand
                {
                    ShopId = shopId,
                    BankAccountNumber = bankingInfo.BankAccountNumber,
                    BankName = bankingInfo.BankName,
                    TaxNumber = bankingInfo.TaxNumber,
                    UpdatedBy = updatedByAccountId.ToString()
                };

                var result = await _mediator.Send(command);
                return result;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi cập nhật thông tin ngân hàng của shop {ShopId}", shopId);
                throw;
            }
        }

        public async Task<bool> IsShopNameUniqueAsync(string shopName, Guid? excludeId = null)
        {
            try
            {
                return await _shopRepository.IsNameUniqueAsync(shopName, excludeId);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi kiểm tra tên shop {ShopName}", shopName);
                return false;
            }
        }

        #endregion

        #region Shop Member Management

        public async Task<bool> AddShopMemberAsync(Guid shopId, Guid accountId, string role, Guid addedByAccountId)
        {
            try
            {
                // Kiểm tra shop tồn tại
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null)
                {
                    _logger.LogWarning("Không thể thêm thành viên: Shop {ShopId} không tồn tại", shopId);
                    return false;
                }

                // Kiểm tra người thực hiện có quyền thêm thành viên
                if (!await HasShopPermissionAsync(shopId, addedByAccountId, "Owner"))
                {
                    _logger.LogWarning("Tài khoản {AccountId} không có quyền thêm thành viên vào shop {ShopId}", addedByAccountId, shopId);
                    return false;
                }

                // Cập nhật thông tin liên kết Account-Shop
                await _accountServiceClient.UpdateAccountShopInfoAsync(accountId, shopId);

                _logger.LogInformation("Đã thêm thành viên {AccountId} vào shop {ShopId} với vai trò {Role}", accountId, shopId, role);
                return true;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi thêm thành viên {AccountId} vào shop {ShopId}", accountId, shopId);
                return false;
            }
        }

        public async Task<bool> RemoveShopMemberAsync(Guid shopId, Guid accountId, Guid removedByAccountId)
        {
            try
            {
                // Kiểm tra shop tồn tại
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null)
                {
                    _logger.LogWarning("Không thể xóa thành viên: Shop {ShopId} không tồn tại", shopId);
                    return false;
                }

                // Kiểm tra người thực hiện có quyền xóa thành viên
                if (!await HasShopPermissionAsync(shopId, removedByAccountId, "Owner"))
                {
                    _logger.LogWarning("Tài khoản {AccountId} không có quyền xóa thành viên khỏi shop {ShopId}", removedByAccountId, shopId);
                    return false;
                }

                // Không cho phép xóa Owner
                if (!await IsShopMemberAsync(shopId, accountId) ||
                    (Guid.TryParse(shop.CreatedBy, out var owner) && owner == accountId))
                {
                    _logger.LogWarning("Không thể xóa chủ sở hữu khỏi shop {ShopId}", shopId);
                    return false;
                }

                // Cập nhật thông tin liên kết Account-Shop (gán null cho ShopId)
                await _accountServiceClient.UpdateAccountShopInfoAsync(accountId, Guid.Empty);

                _logger.LogInformation("Đã xóa thành viên {AccountId} khỏi shop {ShopId}", accountId, shopId);
                return true;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi xóa thành viên {AccountId} khỏi shop {ShopId}", accountId, shopId);
                return false;
            }
        }

        public async Task<IEnumerable<ShopMemberDto>> GetShopMembersAsync(Guid shopId)
        {
            var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
            if (shop == null || shop.IsDeleted) return Array.Empty<ShopMemberDto>();
            var accounts = await _accountServiceClient.GetAccountsByShopIdAsync(shopId);
            Guid.TryParse(shop.CreatedBy, out var owner);
            return accounts.Select(a => new ShopMemberDto
            {
                AccountId = a.Id,
                FullName = a.Fullname,
                Role = a.Id == owner ? "Owner" : a.Role.ToString()
            }).ToList();
        }

        public async Task<bool> IsShopMemberAsync(Guid shopId, Guid accountId)
        {
            if (shopId == Guid.Empty || accountId == Guid.Empty) return false;
            var account = await _accountServiceClient.GetAccountByAccountIdAsync(accountId);
            return account.Id == accountId && account.IsActive &&
                Guid.TryParse(account.ShopId, out var linkedShop) && linkedShop == shopId;
        }

        public async Task<bool> HasShopPermissionAsync(Guid shopId, Guid accountId, string requiredRole)
        {
            // Owner is the only shop-level role currently persisted, via the shop creator.
            if (string.IsNullOrWhiteSpace(requiredRole) || !requiredRole.Split(',', StringSplitOptions.TrimEntries)
                .Contains("Owner", StringComparer.OrdinalIgnoreCase)) return false;

            var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
            return shop is { IsDeleted: false } && Guid.TryParse(shop.CreatedBy, out var owner) &&
                owner == accountId && await IsShopMemberAsync(shopId, accountId);
        }

        #endregion


        #region Shop Status Management

        public async Task<ShopDto> UpdateShopStatusAsync(Guid shopId, bool active, Guid updatedByAccountId)
        {
            try
            {
                // Kiểm tra shop tồn tại
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null)
                {
                    _logger.LogWarning("Không thể cập nhật trạng thái: Shop {ShopId} không tồn tại", shopId);
                    return null;
                }

                // Kiểm tra người thực hiện có quyền cập nhật trạng thái
                if (!await HasShopPermissionAsync(shopId, updatedByAccountId, "Owner"))
                {
                    _logger.LogWarning("Tài khoản {AccountId} không có quyền cập nhật trạng thái của shop {ShopId}", updatedByAccountId, shopId);
                    return null;
                }

                // Cập nhật trạng thái
                if (active)
                {
                    shop.Activate(updatedByAccountId.ToString());
                }
                else
                {
                    shop.Deactivate(updatedByAccountId.ToString());
                }

                // Lưu thay đổi
                await _shopRepository.ReplaceAsync(shop.Id.ToString(), shop);

                // Chuyển đổi sang DTO
                var shopDto = MapShopToDto(shop);

                _logger.LogInformation("Đã cập nhật trạng thái của shop {ShopId} thành {Status}", shopId, active ? "Active" : "Inactive");
                return shopDto;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi cập nhật trạng thái của shop {ShopId}", shopId);
                return null;
            }
        }

        public async Task<ShopDto> ApproveShopAsync(Guid shopId, Guid approvedByAccountId)
        {
            try
            {
                var command = new ApproveShopCommand
                {
                    ShopId = shopId,
                    ApprovedBy = approvedByAccountId.ToString()
                };

                var result = await _mediator.Send(command);
                return result;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi phê duyệt shop {ShopId}", shopId);
                return null;
            }
        }

        public async Task<ShopDto> RejectShopAsync(Guid shopId, string reason, Guid rejectedByAccountId)
        {
            try
            {
                var command = new RejectShopCommand
                {
                    ShopId = shopId,
                    RejectionReason = reason,
                    RejectedBy = rejectedByAccountId.ToString()
                };

                var result = await _mediator.Send(command);
                return result;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi từ chối shop {ShopId}", shopId);
                return null;
            }
        }
        public async Task<ShopDto> UpdateProductCountAsync(Guid shopId, int totalProduct, Guid updatedByAccountId)
        {
            try
            {
                // Kiểm tra shop tồn tại
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null)
                {
                    _logger.LogWarning("Không thể cập nhật số lượng sản phẩm: Shop {ShopId} không tồn tại", shopId);
                    return null;
                }

                // Kiểm tra người thực hiện có quyền cập nhật
                if (!await HasShopPermissionAsync(shopId, updatedByAccountId, "Owner"))
                {
                    _logger.LogWarning("Tài khoản {AccountId} không có quyền cập nhật số lượng sản phẩm của shop {ShopId}", updatedByAccountId, shopId);
                    return null;
                }

                // Cập nhật số lượng sản phẩm
                shop.UpdateProductCount(totalProduct, updatedByAccountId.ToString());

                // Lưu thay đổi
                await _shopRepository.ReplaceAsync(shop.Id.ToString(), shop);

                // Chuyển đổi sang DTO
                var shopDto = MapShopToDto(shop);

                _logger.LogInformation("Đã cập nhật số lượng sản phẩm của shop {ShopId} thành {TotalProduct}", shopId, totalProduct);
                return shopDto;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi cập nhật số lượng sản phẩm của shop {ShopId}", shopId);
                return null;
            }
        }
        

        #endregion
        public async Task<ShopDto> UpdateShopCompletionRateAsync(Guid shopId, decimal rateChange, Guid updatedByAccountId)
        {
            try
            {
                // Kiểm tra shop tồn tại
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null)
                {
                    _logger.LogWarning("Không thể cập nhật tỷ lệ hoàn thành: Shop {ShopId} không tồn tại", shopId);
                    return null;
                }

                // Tính toán giá trị tỷ lệ mới
                decimal newRate = Math.Clamp(shop.CompleteRate + rateChange, 0, 100);

                // Cập nhật tỷ lệ hoàn thành
                shop.UpdateCompleteRate(newRate, updatedByAccountId.ToString());

                // Lưu thay đổi
                await _shopRepository.ReplaceAsync(shop.Id.ToString(), shop);

                // Chuyển đổi sang DTO
                var shopDto = MapShopToDto(shop);

                _logger.LogInformation("Đã cập nhật tỷ lệ hoàn thành của shop {ShopId} thành {CompleteRate}", shopId, newRate);
                return shopDto;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi cập nhật tỷ lệ hoàn thành của shop {ShopId}", shopId);
                throw;
            }
        }
        public async Task<ShopDto> SyncProductCountFromProductServiceAsync(Guid shopId)
        {
            try
            {
                // Kiểm tra shop tồn tại
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null)
                {
                    _logger.LogWarning("Không thể đồng bộ số lượng sản phẩm: Shop {ShopId} không tồn tại", shopId);
                    return null;
                }

                // Lấy số lượng sản phẩm từ Product Service
                var productCount = await _productServiceClient.GetProductCountByShopIdAsync(shopId, activeOnly: true);

                // Cập nhật số lượng sản phẩm
                shop.UpdateProductCount(productCount, "System");

                // Lưu thay đổi
                await _shopRepository.ReplaceAsync(shop.Id.ToString(), shop);

                // Chuyển đổi sang DTO
                var shopDto = MapShopToDto(shop);

                _logger.LogInformation("Đã đồng bộ số lượng sản phẩm của shop {ShopId} thành {TotalProduct}", shopId, productCount);
                return shopDto;
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Lỗi khi đồng bộ số lượng sản phẩm của shop {ShopId}", shopId);
                return null;
            }
        }
        public async Task<ShopDto?> UpdateShopRatingAsync(Guid shopId, decimal newRating, string? modifier = null)
        {
            try
            {
                var shop = await _shopRepository.GetByIdAsync(shopId.ToString());
                if (shop == null || shop.IsDeleted)
                    return null;

                // ✅ Sử dụng method AddReview có sẵn trong Shop entity
                shop.AddReview(newRating, modifier);

                await _shopRepository.ReplaceAsync(shopId.ToString(), shop);

                _logger.LogInformation("Updated shop {ShopId} rating. New average: {NewRating}, Total reviews: {TotalReviews}",
                    shopId, shop.RatingAverage, shop.TotalReview);

                return MapShopToDto(shop);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error updating shop {ShopId} rating", shopId);
                throw;
            }
        }
        #region Helper Methods

        private ShopDto MapShopToDto(Shop shop)
        {
            return new ShopDto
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
                Status = shop.Status == ShopStatus.Active,
                CreatedAt = shop.CreatedAt,
                CreatedBy = shop.CreatedBy,
                LastModifiedAt = shop.LastModifiedAt,
                LastModifiedBy = shop.LastModifiedBy,
                AccountId = Guid.TryParse(shop.CreatedBy, out var owner) ? owner : Guid.Empty
            };
        }
        #endregion
    }
}
