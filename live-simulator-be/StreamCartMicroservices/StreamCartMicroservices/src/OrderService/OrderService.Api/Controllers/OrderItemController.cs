using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.Extensions.Logging;
using OrderService.Application.DTOs.OrderItemDTOs;
using OrderService.Application.Interfaces.IServices;
using System;
using System.Collections.Generic;
using System.Threading.Tasks;

namespace OrderService.Api.Controllers
{
    [Route("api/order-items")]
    [ApiController]
    public class OrderItemController : ControllerBase
    {
        private readonly IOrderItemService _orderItemService;
        private readonly ILogger<OrderItemController> _logger;

        public OrderItemController(IOrderItemService orderItemService, ILogger<OrderItemController> logger)
        {
            _orderItemService = orderItemService ?? throw new ArgumentNullException(nameof(orderItemService));
            _logger = logger ?? throw new ArgumentNullException(nameof(logger));
        }

        /// <summary>
        /// Gets an order item by ID
        /// </summary>
        /// <param name="id">Order item ID</param>
        /// <returns>Order item details</returns>
        [HttpGet("{id}")]
        [ProducesResponseType(StatusCodes.Status200OK)]
        [ProducesResponseType(StatusCodes.Status404NotFound)]
        [ProducesResponseType(StatusCodes.Status500InternalServerError)]
        public async Task<ActionResult<OrderItemDto>> GetOrderItemById(Guid id)
        {
            try
            {
                var orderItem = await _orderItemService.GetOrderItemByIdAsync(id);
                if (orderItem == null)
                {
                    return NotFound();
                }
                return Ok(orderItem);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error retrieving order item with ID {OrderItemId}", id);
                return StatusCode(StatusCodes.Status500InternalServerError, "An error occurred while retrieving the order item");
            }
        }

        /// <summary>
        /// Gets all order items for an order
        /// </summary>
        /// <param name="orderId">Order ID</param>
        /// <returns>Collection of order items</returns>
        [HttpGet("by-order/{orderId}")]
        [ProducesResponseType(StatusCodes.Status200OK)]
        [ProducesResponseType(StatusCodes.Status500InternalServerError)]
        public async Task<ActionResult<IEnumerable<OrderItemDto>>> GetOrderItemsByOrderId(Guid orderId)
        {
            try
            {
                var orderItems = await _orderItemService.GetOrderItemsByOrderIdAsync(orderId);
                return Ok(orderItems);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error retrieving order items for order {OrderId}", orderId);
                return StatusCode(StatusCodes.Status500InternalServerError, "An error occurred while retrieving the order items");
            }
        }

        /// <summary>
        /// Gets sales statistics for a product
        /// </summary>
        /// <param name="productId">Product ID</param>
        /// <param name="shopId">Shop ID (optional)</param>
        /// <param name="startDate">Start date (optional)</param>
        /// <param name="endDate">End date (optional)</param>
        /// <returns>Product sales statistics</returns>
        [HttpGet("statistics/product/{productId}")]
        [ProducesResponseType(StatusCodes.Status200OK)]
        [ProducesResponseType(StatusCodes.Status404NotFound)]
        [ProducesResponseType(StatusCodes.Status500InternalServerError)]
        public async Task<ActionResult<ProductSalesStatisticsDto>> GetProductSalesStatistics(
            Guid productId,
            [FromQuery] Guid? shopId = null,
            [FromQuery] DateTime? startDate = null,
            [FromQuery] DateTime? endDate = null)
        {
            try
            {
                var statistics = await _orderItemService.GetProductSalesStatisticsAsync(productId, shopId, startDate, endDate);
                if (statistics == null)
                {
                    return NotFound();
                }

                return Ok(statistics);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error retrieving sales statistics for product {ProductId}", productId);
                return StatusCode(StatusCodes.Status500InternalServerError, "An error occurred while retrieving the statistics");
            }
        }

        /// <summary>
        /// Gets sales statistics for all products in a shop
        /// </summary>
        /// <param name="shopId">Shop ID</param>
        /// <param name="startDate">Start date (optional)</param>
        /// <param name="endDate">End date (optional)</param>
        /// <param name="topProductsLimit">Limit for top selling products (optional)</param>
        /// <returns>Collection of product sales statistics</returns>
        [HttpGet("statistics/shop/{shopId}")]
        [ProducesResponseType(StatusCodes.Status200OK)]
        [ProducesResponseType(StatusCodes.Status500InternalServerError)]
        public async Task<ActionResult<IEnumerable<ProductSalesStatisticsDto>>> GetShopSalesStatistics(
            Guid shopId,
            [FromQuery] DateTime? startDate = null,
            [FromQuery] DateTime? endDate = null,
            [FromQuery] int? topProductsLimit = null)
        {
            try
            {
                var statistics = await _orderItemService.GetShopSalesStatisticsAsync(shopId, startDate, endDate, topProductsLimit);
                return Ok(statistics);
            }
            catch (Exception ex)
            {
                _logger.LogError(ex, "Error retrieving sales statistics for shop {ShopId}", shopId);
                return StatusCode(StatusCodes.Status500InternalServerError, "An error occurred while retrieving the statistics");
            }
        }

    }
    public class UpdateOrderItemDto
    {
        public int Quantity { get; set; }
        public decimal UnitPrice { get; set; }
        public decimal DiscountAmount { get; set; }
        public string Notes { get; set; }
    }
    public class ApplyRefundDto
    {
        public Guid RefundRequestId { get; set; }
    }
}