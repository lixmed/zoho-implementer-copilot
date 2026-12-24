"""An invented Creator app with several linked forms, written like a real .ds export.

The layout (blocks, tabs, `values  = Form.ID`, `Name as "Label"`) follows exports that people have
published. Everything in it is made up.
"""
# ruff: noqa: E101

SERVICE_DS = r"""/*
 * Author       : acme
 * Generated on : 01-Dec-2026 10:00:00
 * Version      : 1.0
 */
 application "Service Desk"
 {
 	date format = "dd-MMM-yyyy"
 	time zone = "Asia/Kolkata"

 	forms
	{
		form Customers
		{
			success message = "Data Added Successfully!"
			Section
			(
				type = section
	 			row = 1
			)
			must have Full_Name
			(
    			type = text
				displayname = "Full Name"
	 			row = 1
			)
			must have unique Email
			(
				type = email
			)
			Tier
			(
				type = picklist
				values = {"Gold","Standard"}
			)

			actions
			{
				on add
				{
					submit
					(
   						type = submit
   						displayname = "Submit"
					)
				}
			}
		}
		form Parts
		{
			displayname = "Parts"
			must have Part_Name
			(
    			type = text
			)
			Price
			(
				type = USD
			)
		}
		form Orders
		{
			displayname = "Orders"
			must have Customer
			(
				type = picklist	
				values  = Customers.ID
    			displayformat = [Full_Name + " - " + Tier]
				allow new entries = true
				[
					displayname = "Add New"
				]
			)
			Status
			(
				type = picklist
				maxchar = 100
				values = {"New","Waiting","Done"}
				initial value = "New"
			)
			Priority
			(
				type = radiobuttons
				values = {"High","Low"}
			)
			Items
			(
				type = grid
				displayname = "Items"
				must have Part
				(
					type = picklist	
					values  = Parts.ID
    				displayformat = [Part_Name]
				)
				must have Quantity
				(
					type = number
				)
				Unit_Price
				(
					type = USD
				)
			)
			Discount
			(
				type = USD
			)
			Subtotal
			(
				type = USD
			)
			Total
			(
    			type = textarea
    			Formula_Properties
    			(
    						value =  Ifnull(input.Subtotal,0) - Ifnull(input.Discount,0)
    						visibility = false
    			)
			)
			Visits
			(
				type = grid
				values  = Visits.ID
    			bidirectional = Order
			)
		}
		form Visits
		{
			displayname = "Visits"
			must have Order
			(
				type = picklist	
				values  = Orders.ID
    			displayformat = [ID]
			)
			Status
			(
				type = picklist
				values = {"Planned","Waiting"}
			)
			Visit_Date
			(
				type = date
			)
		}
		form Settings
		{
			displayname = "Settings"
			Support_Mail
			(
				type = email
			)
		}
	}
	reports
	{
		default list All_Orders
		{
			displayName = "All Orders"
			show all rows from Orders    
			(
				Customer
				Customer.Tier as "Tier"
				Status
				Total
				custom action "Close"
				(
	  			workflow = Close_Order
				condition = (Status != "Done")
				)
			)
			filters
			(
				Priority
			)
			group by
			(
				Status ascending
			)
		}
		list Waiting_Orders
		{
			displayName = "Waiting Orders"
			show all rows from Orders  [Status == "Waiting" && Customer.Tier == "Gold"]  
			(
				Customer
				Total
			)
		}
		kanban Visit_Board
		{
			displayName = "Visit Board"
			show all rows from Visits    
			(
				Order
				Status
			)
		}
		list Customers_Report
		{
			displayName = "Customers"
			show all rows from Customers    
			(
				Full_Name
				Email
			)
		}
	}
	pages
	{
		 page Dashboard(filter) 
		{
			displayname = "Dashboard"
			Content="<zml>\n<% waiting = Orders[Status == \"Waiting\"].count(); %>\n<a href='#Report:Waiting_Orders'>Sara Haddad</a></zml>"
		}
	}


		 functions
		 {
			 Deluge
			 {
				 void tools.closeOrder(int order_id)
				 {
				 	rec = Orders[ID == order_id];
				 	rec.Status = "Done";
				 	info "closed for sara@client.test";
				 }
				 int countVisits(int order_id)
				 {
				 	Status = "text of its own";
				 	return Visits[Order == order_id && Status == "Planned"].count();
				 }
			 }
		 }

		workflow
		{
		form
		{
			Set_Total as "Set total"
			{
				type =  form
				form = Orders

				record event = on add or edit

				on user input of Items.Quantity
				{
					actions 
					{
						custom deluge script
						(
											part = Parts[ID == row.Part];
										row.Unit_Price = part.Price * row.Quantity;
						)
					}
				}

			}
			Tell_Customer as "Tell the customer"
			{
				type =  form
				form = Orders

				record event = on edit

				on success
				{
					actions 
					{
						custom deluge script
						(
											if(input.Status == "Waiting" && old.Status != input.Status)
										{
											sendmail
											[
												from :zoho.adminuserid
												to :input.Customer.Email
												subject :"Your order, Sara Haddad"
												message :"We are waiting"
											]
											insert into Visits
											[
												Order=input.ID
												Status="Planned"
												Added_User=zoho.loginuser
											];
										}
						)
					}
				}

			}
			Form_Rules as "Form rules"
			{
				type =  form
				form = Orders
				record event = on add

				field rules
				{
					actions 
					{
						hide Discount,Priority;
					}
				}

			}
			Reorder as "Reorder after a visit"
			{
				type =  form
				form = Visits

				record event = on add

				on success
				{
					actions 
					{
						custom deluge script
						(
											newOrder = insert into Orders
										[
											Customer=input.Order.Customer
											Status="New"
											Added_User=zoho.loginuser
										];
										thisapp.tools.closeOrder(input.Order);
						)
					}
				}

			}
		}
		schedule
		{
			Remind as "Remind"
			{
				type =  schedule
				status = inactive
				start = "2026-12-01 09:00:00"
				frequency = daily
				on start
				{
					actions
					{
						custom deluge script
						(
							for each  o in Orders[Status == "Waiting"]
							{
								o.Priority = "High";
							}
						)
					}
				}
			}
			Before_Visit as "Before a visit"
			{
				type =  schedule
				form = Visits
				start = before 1 hours from Visit_Date
				on start
				{
					actions  (Status is not null)
					{
						sendmail
						(
							from : "zoho.adminuserid"
							to : Order.Customer.Email
							subject : "Reminder"
						)
					}
				}
			}
		}
		functions
		{
			Close_Order as "Close order"
			{
				type =  functions
				form = Orders
				execution type = for each record	
				on start
				{
					actions 
					{
					on click
					(
						thisapp.tools.closeOrder(input.ID);
						openUrl("#Report:Waiting_Orders","same window");
					)
					}
				}
			}
		}
		}
	share_settings
	{
			"Support"
			{
				name = "Support"
				ModulePermissions
				{
					Orders
					{
						enabled= Create,Viewall 
						ReportPermissions
						{
							Waiting_Orders={"View"}
						}
						FieldPermissions
						{
							Status{visibility:true,readonly:false}
						}
					}
				}
			}
	}
	web
	{
		forms
		{
			form Orders
			{
				label placement = left
			}
		}
	}
 }
"""
